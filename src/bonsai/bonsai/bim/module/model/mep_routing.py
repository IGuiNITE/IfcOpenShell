# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
#
# This file is part of Bonsai.
#
# Bonsai is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Bonsai is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Bonsai.  If not, see <http://www.gnu.org/licenses/>.
#
# This file was generated with the assistance of an AI coding tool.
"""Choose the fittings of pipe and duct runs from routing preferences, and place fittings from a library."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, permutations
from math import cos, radians
from typing import Union

import bpy
import ifcopenshell
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.placement
import numpy as np
from mathutils import Matrix, Vector
from mathutils.geometry import intersect_line_line

import bonsai.tool as tool
from bonsai.bim.module.model.mep import MEPGenerator
from bonsai.bim.module.model.profile import DumbProfileJoiner

# In SI units.
MIN_SEGMENT_LENGTH = 0.01
AXIS_TOLERANCE = 1e-3
# How much a turn may differ from the angle of a library fitting. Sloped runs are never exactly square to a riser.
ANGLE_TOLERANCE = radians(2)


class JunctionError(Exception):
    pass


@dataclass
class FittingLeg:
    """Where a port of a fitting is, and the direction in which it faces outwards."""

    position: Vector
    direction: Vector


@dataclass
class FittingPlacement:
    fitting_type: ifcopenshell.entity_instance
    matrix: Matrix
    lengths: list[float]
    """From the intersection of the axes to each of the ports, in the order of the directions that were asked for."""


class RoutingPreferences:
    """The preferences for a run, where those of its systems take precedence over those of its segment types."""

    def __init__(
        self,
        segment_types: Sequence[Union[ifcopenshell.entity_instance, None]],
        systems: Sequence[ifcopenshell.entity_instance] = (),
    ) -> None:
        self.angles: list[float] = []
        self.bend_radius: Union[float, None] = None
        self.bend_length: Union[float, None] = None
        self.fittings: list[tuple[ifcopenshell.entity_instance, ...]] = []
        for element in (*systems, *segment_types):
            if not element or not (data := tool.System.get_routing_preferences(element)):
                continue
            self.angles = self.angles or data["angles"]
            if self.bend_radius is None:
                self.bend_radius, self.bend_length = data["bend_radius"], data["bend_length"]
            for row in data["fittings"]:
                run_type = row["segment_type"] or (element if element.is_a("IfcTypeObject") else None)
                self.fittings.append((row["fitting_type"], run_type, row["other_segment_type"]))

    @property
    def has_elbows(self) -> bool:
        return self.bend_radius is not None or any(
            len(tool.System.get_ports(fitting_type)) == 2 for fitting_type, _, _ in self.fittings
        )

    def get_fitting_types(
        self, run_type: ifcopenshell.entity_instance, other_type: ifcopenshell.entity_instance
    ) -> list[ifcopenshell.entity_instance]:
        """Fitting types that connect two segment types. For branches the first one is the main."""
        results = []
        for fitting_type, fitting_run_type, fitting_other_type in self.fittings:
            if fitting_run_type is None:
                is_match = run_type == other_type if fitting_other_type is None else other_type == fitting_other_type
            else:
                sizes = (fitting_run_type, fitting_other_type or fitting_run_type)
                is_match = sizes == (run_type, other_type)
                if len(tool.System.get_ports(fitting_type)) == 2:
                    is_match = is_match or sizes == (other_type, run_type)
            if is_match and fitting_type not in results:
                results.append(fitting_type)
        return results

    def find_fitting(
        self,
        run_type: ifcopenshell.entity_instance,
        other_type: ifcopenshell.entity_instance,
        point: Vector,
        directions: list[Vector],
        sizes: Union[list[float], None] = None,
    ) -> Union[FittingPlacement, None]:
        """Find a fitting for segments that lead away from a point, and how to place it."""
        for fitting_type in self.get_fitting_types(run_type, other_type):
            if placement := get_fitting_placement(fitting_type, point, directions, sizes):
                return placement

    def is_allowed_angle(self, angle: float) -> bool:
        """Whether a run may turn by an angle in radians."""
        return not self.angles or any(abs(angle - radians(allowed)) < ANGLE_TOLERANCE for allowed in (0, *self.angles))


def get_fitting_legs(fitting_type: ifcopenshell.entity_instance) -> tuple[Vector, list[FittingLeg]] | None:
    """The point where the axes of a fitting meet and its ports in local space and SI units.

    The Z axis of ports should face outwards. As a fallback for libraries that do not orient
    their ports, the origin of the fitting is assumed to be where its axes meet."""
    matrices = [
        Matrix(ifcopenshell.util.placement.get_placement(port.ObjectPlacement, should_return_si=True).tolist())
        for port in tool.System.get_ports(fitting_type)
        if port.ObjectPlacement
    ]
    if len(matrices) < 2:
        return None
    positions = [matrix.translation.copy() for matrix in matrices]
    for directions in ([matrix.col[2].to_3d() for matrix in matrices], positions):
        if any(direction.length < AXIS_TOLERANCE for direction in directions):
            continue
        legs = [FittingLeg(p, d.normalized()) for p, d in zip(positions, directions)]
        if (center := get_fitting_center(legs)) is not None:
            return center, legs


def get_fitting_center(legs: list[FittingLeg]) -> Union[Vector, None]:
    if any(a.direction.angle(b.direction) < ANGLE_TOLERANCE for a, b in combinations(legs, 2)):
        return None
    if all(abs(legs[0].direction.dot(leg.direction)) > cos(ANGLE_TOLERANCE) for leg in legs):
        # The axes are in line, so any point in between the ports will do.
        center = sum((leg.position for leg in legs), Vector()) / len(legs)
    else:
        # The point closest to all axes.
        a, b = np.zeros((3, 3)), np.zeros(3)
        for leg in legs:
            direction = np.array(leg.direction)
            projection = np.eye(3) - np.outer(direction, direction)
            a += projection
            b += projection @ np.array(leg.position)
        center = Vector(np.linalg.solve(a, b))
    for leg in legs:
        offset = leg.position - center
        length = offset.dot(leg.direction)
        if length < AXIS_TOLERANCE or (offset - leg.direction * length).length > AXIS_TOLERANCE:
            return None
    return center


def get_fitting_placement(
    fitting_type: ifcopenshell.entity_instance,
    point: Vector,
    directions: list[Vector],
    sizes: Union[list[float], None] = None,
) -> Union[FittingPlacement, None]:
    """Place a fitting at a point so that its ports face in the given directions, or None if it does not fit.

    If sizes are given, the larger ports are placed on the side of the larger segments."""
    if not (result := get_fitting_legs(fitting_type)) or len(result[1]) != len(directions):
        return None
    center, legs = result
    best = None
    for order in permutations(legs):
        rotation = get_rotation([leg.direction for leg in order], directions)
        error = max((rotation @ leg.direction).angle(d) for leg, d in zip(order, directions))
        if error > ANGLE_TOLERANCE:
            continue
        if sizes:
            port_sizes = [get_port_size(fitting_type, leg) for leg in order]
            error += sum(abs(a - b) for a, b in zip(port_sizes, sizes))
        if best is None or error < best[0] - 1e-4:
            best = (error, rotation, order)
    if not best:
        return None
    _, rotation, order = best
    matrix = Matrix.Translation(point) @ rotation.to_4x4() @ Matrix.Translation(-center)
    return FittingPlacement(fitting_type, matrix, [(leg.position - center).length for leg in order])


def get_rotation(current: list[Vector], target: list[Vector]) -> Matrix:
    """The rotation that aligns the first direction, and the plane of the first two that are not in line."""
    for a, b in combinations(range(len(current)), 2):
        if all(abs(d[a].dot(d[b])) < cos(ANGLE_TOLERANCE) for d in (current, target)):
            frames = []
            for d in (current, target):
                y_axis = d[a].cross(d[b]).normalized()
                frames.append(Matrix((d[a], y_axis, d[a].cross(y_axis))).transposed())
            return frames[1] @ frames[0].transposed()
    return current[0].rotation_difference(target[0]).to_matrix()


def get_port_size(fitting_type: ifcopenshell.entity_instance, leg: FittingLeg) -> float:
    """How far the geometry extends from the axis at a port."""
    obj = tool.Ifc.get_object(fitting_type)
    if not obj or not obj.data:
        return 0
    offsets = [vertex.co - leg.position for vertex in obj.data.vertices]
    return max(
        (offset.length for offset in offsets if abs(offset.dot(leg.direction)) < AXIS_TOLERANCE),
        default=0,
    )


def place_fitting(
    fitting_type: ifcopenshell.entity_instance, matrix: Matrix, neighbour: ifcopenshell.entity_instance
) -> ifcopenshell.entity_instance:
    """Create an occurrence of a fitting type in the container of a neighbour."""
    # The container is taken from the selected object.
    tool.Blender.select_and_activate_single_object(bpy.context, tool.Ifc.get_object(neighbour))
    bpy.ops.bim.add_occurrence(relating_type_id=fitting_type.id())
    obj = bpy.context.active_object
    obj.matrix_world = matrix
    bpy.context.view_layer.update()
    tool.Model.sync_object_ifc_position(obj)
    return tool.Ifc.get_entity(obj)


def connect_fitting(
    fitting: ifcopenshell.entity_instance, port: ifcopenshell.entity_instance, direction: str = "NOTDEFINED"
) -> None:
    """Connect a port to the closest port of a fitting."""
    position = tool.System.get_port_world_position(port)
    fitting_port = min(
        tool.System.get_ports(fitting), key=lambda p: (tool.System.get_port_world_position(p) - position).length
    )
    ifcopenshell.api.system.connect_port(tool.Ifc.get(), port1=port, port2=fitting_port, direction=direction)


class SegmentEnd:
    """The end of a segment that is closest to a point."""

    def __init__(self, element: ifcopenshell.entity_instance, point: Vector) -> None:
        self.element = element
        self.obj = tool.Ifc.get_object(element)
        start, end = tool.Model.get_flow_segment_axis(self.obj)
        self.is_start = (start - point).length < (end - point).length
        self.near, self.far = (start, end) if self.is_start else (end, start)

    @property
    def port(self) -> ifcopenshell.entity_instance:
        return MEPGenerator.get_segment_data(self.element)["start_port" if self.is_start else "end_port"]

    def check_room(self, co: Vector) -> None:
        if (co - self.far).dot(self.near - self.far) / (self.near - self.far).length < MIN_SEGMENT_LENGTH:
            raise JunctionError("There is too little room for the fitting.")

    def move(self, co: Vector) -> None:
        DumbProfileJoiner().join_E(self.obj, co, "ATSTART" if self.is_start else "ATEND")


def add_elbow(
    start: ifcopenshell.entity_instance, end: ifcopenshell.entity_instance, preferences: RoutingPreferences
) -> ifcopenshell.entity_instance:
    """Connect two segments of the same type with the preferred elbow, or else with a generated bend.

    Nothing is changed if a JunctionError is raised."""
    axes = [tool.Model.get_flow_segment_axis(tool.Ifc.get_object(element)) for element in (start, end)]
    points = intersect_line_line(*axes[0], *axes[1])
    if not points or (points[0] - points[1]).length > AXIS_TOLERANCE:
        raise JunctionError("The axes of the segments do not meet.")
    point = points[0]
    ends = [SegmentEnd(element, point) for element in (start, end)]
    directions = [(end.far - point).normalized() for end in ends]
    segment_types = [ifcopenshell.util.element.get_type(element) for element in (start, end)]
    if placement := preferences.find_fitting(*segment_types, point, directions):
        return add_library_fitting(placement, point, directions, ends)

    kwargs = {}
    if preferences.bend_radius is not None:
        length = preferences.bend_length or MIN_SEGMENT_LENGTH
        kwargs = {"radius": preferences.bend_radius, "start_length": length, "end_length": length}
    try:
        bpy.ops.bim.mep_add_bend(start_segment_id=start.id(), end_segment_id=end.id(), **kwargs)
    except RuntimeError as e:
        raise JunctionError(str(e)) from e
    if not (bend := tool.System.find_bridging_fitting(start, end)):
        raise JunctionError("The bend could not be created.")
    return bend


def add_reducer(
    start: ifcopenshell.entity_instance, end: ifcopenshell.entity_instance, preferences: RoutingPreferences
) -> ifcopenshell.entity_instance:
    """Connect two segments in line of different types. ``end`` has to start where ``start`` ends.

    Nothing is changed if a JunctionError is raised."""
    end_axis = tool.Model.get_flow_segment_axis(tool.Ifc.get_object(end))
    start_end = SegmentEnd(start, sum(end_axis, Vector()) / 2)
    ends = [start_end, SegmentEnd(end, start_end.near)]
    direction = (ends[1].far - ends[0].near).normalized()
    directions = [-direction, direction]
    segment_types = [ifcopenshell.util.element.get_type(element) for element in (start, end)]
    sizes = [max(segment_end.obj.dimensions.xy) / 2 for segment_end in ends]
    if placement := preferences.find_fitting(*segment_types, ends[0].near, directions, sizes):
        # Only the new segment is trimmed.
        offset = direction * placement.lengths[0]
        placement.matrix = Matrix.Translation(offset) @ placement.matrix
        return add_library_fitting(placement, ends[0].near + offset, directions, ends)
    try:
        bpy.ops.bim.mep_add_transition(start_segment_id=start.id(), end_segment_id=end.id())
    except RuntimeError as e:
        raise JunctionError(str(e)) from e
    if not (transition := tool.System.find_bridging_fitting(start, end)):
        raise JunctionError("The transition could not be created.")
    return transition


def add_library_fitting(
    placement: FittingPlacement, point: Vector, directions: list[Vector], ends: list[SegmentEnd]
) -> ifcopenshell.entity_instance:
    targets = [point + direction * length for direction, length in zip(directions, placement.lengths)]
    for end, target in zip(ends, targets):
        end.check_room(target)
    for end, target in zip(ends, targets):
        if (end.near - target).length > 1e-5:
            end.move(target)
    bpy.context.view_layer.update()
    fitting = place_fitting(placement.fitting_type, placement.matrix, ends[0].element)
    for end in ends:
        connect_fitting(fitting, end.port)
    return fitting
