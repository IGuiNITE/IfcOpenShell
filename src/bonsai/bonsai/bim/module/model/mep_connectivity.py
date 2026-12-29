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
"""Keep MEP elements connected at their ports when one of them is moved or resized.

As few elements as possible are changed. It is first planned without touching the model, so that a network
that cannot follow is left as it was, and the ports that would come apart are shown instead."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from math import radians
from typing import Union

import bpy
import ifcopenshell
from bpy_extras import view3d_utils
from gpu_extras.presets import draw_circle_2d
from mathutils import Vector
from mathutils.geometry import intersect_line_line

import bonsai.tool as tool
from bonsai.bim.module.model.mep import MEPGenerator
from bonsai.bim.module.model.mep_slope import Axis, NetworkPlan, apply_network_plan

# In SI units. Ports that are closer than this are considered to be in contact.
TOLERANCE = 1e-4
# Ports of elements that nothing was planned for are only reported from this distance.
GAP_TOLERANCE = 1e-3
MIN_LENGTH = 0.01
# How much a segment may turn to reach a port that cannot move, without another fitting.
MAX_TILT = radians(3)

# Elements that are part of a run, and so move along with it. Others, such as terminals and pumps, stay in place.
INLINE_CLASSES = ("IfcFlowFitting", "IfcFlowController", "IfcFlowTreatmentDevice")


@dataclass
class PortGap:
    """A connection whose ports are apart."""

    port: ifcopenshell.entity_instance
    connected_port: ifcopenshell.entity_instance
    position: Vector
    target: Vector


class NetworkError(Exception):
    """The network cannot follow without coming apart."""

    def __init__(self, message: str, gap: Union[PortGap, None] = None) -> None:
        super().__init__(message)
        self.gap = gap


class ConnectionPlanner:
    """Work out how the elements that are connected to ``sources``, which were already changed, have to follow.

    :param move_equipment: Also move terminals, pumps and other equipment, instead of keeping them in place.
    """

    def __init__(self, sources: list[ifcopenshell.entity_instance], move_equipment: bool = False) -> None:
        self.sources = sources
        self.move_equipment = move_equipment
        self.plan = NetworkPlan()
        self.visited: set[ifcopenshell.entity_instance] = set(sources)

    def create_plan(self) -> NetworkPlan:
        for source in self.sources:
            for port in tool.System.get_ports(source):
                self.follow_port(port)
        return self.plan

    def follow_port(self, port: ifcopenshell.entity_instance) -> None:
        """Bring whatever is connected to a port, whose element is already planned, to that port."""
        connected_port = tool.System.get_connected_port(port)
        element = tool.System.get_port_relating_element(connected_port) if connected_port else None
        if not element or getattr(port, "PredefinedType", None) == "WIRELESS":
            return
        previous = tool.System.get_port_relating_element(port)
        if is_mitred(element, previous):
            offset = self.get_mitre_offset(element, previous)
        else:
            offset = self.get_position(port) - self.get_position(connected_port)
        gap = PortGap(
            connected_port, port, self.get_position(connected_port), self.get_position(connected_port) + offset
        )

        if element in self.visited:
            if offset.length > TOLERANCE and not self.is_source_pair(element, previous):
                raise NetworkError(f"{get_name(element)} would have to be in two places at once.", gap)
            return
        self.visited.add(element)
        if element.is_a("IfcFlowSegment"):
            self.follow_segment(element, previous, connected_port, offset, gap)
        elif offset.length > TOLERANCE:
            self.follow_as_is(element, connected_port, offset, gap)

    def is_source_pair(self, a: ifcopenshell.entity_instance, b: ifcopenshell.entity_instance) -> bool:
        # The user has placed both of them, so there is nothing to plan.
        return a in self.sources and b in self.sources

    def follow_as_is(
        self,
        element: ifcopenshell.entity_instance,
        connected_port: ifcopenshell.entity_instance,
        offset: Vector,
        gap: PortGap,
    ) -> None:
        if not tool.Ifc.get_object(element):
            raise NetworkError(f"{get_name(element)} is not loaded.", gap)
        if not self.move_equipment and not any(element.is_a(ifc_class) for ifc_class in INLINE_CLASSES):
            raise NetworkError(f"{get_name(element)} would have to move by {offset.length:.3f} m.", gap)
        self.plan.offsets[element] = offset
        self.continue_from(element, connected_port)

    def continue_from(
        self, element: ifcopenshell.entity_instance, connected_port: ifcopenshell.entity_instance
    ) -> None:
        for port in tool.System.get_ports(element):
            if port != connected_port:
                self.follow_port(port)

    def follow_segment(
        self,
        segment: ifcopenshell.entity_instance,
        previous: ifcopenshell.entity_instance,
        connected_port: ifcopenshell.entity_instance,
        offset: Vector,
        gap: PortGap,
    ) -> None:
        if not tool.Ifc.get_object(segment):
            raise NetworkError(f"{get_name(segment)} is not loaded.", gap)
        axis = self.get_axis(segment)
        is_start = connected_port == MEPGenerator.get_segment_data(segment).get("start_port")
        near, far = axis if is_start else axis[::-1]
        direction = (far - near).normalized()
        if is_mitred(segment, previous):
            # The end of a mitred segment is recut where the axes meet.
            joint = intersect_line_line(*axis, *self.get_axis(previous))[0]
            if (joint - near).length > TOLERANCE:
                near = joint
        elif offset.length <= TOLERANCE:
            return
        lateral = offset - direction * offset.dot(direction)
        new_near = near + offset
        new_far = far + lateral
        new_length = (new_far - new_near).dot(direction)

        if new_length < MIN_LENGTH:
            # It cannot absorb the difference in length, so move it as it is.
            old_near = axis[0 if is_start else 1]
            self.set_axis(segment, new_near, new_near + (far - old_near), is_start)
            self.continue_from(segment, connected_port)
            return
        if lateral.length <= TOLERANCE:
            # Nothing beyond it has to move.
            self.set_axis(segment, new_near, far, is_start)
            return
        try:
            with self.attempt():
                self.set_axis(segment, new_near, new_far, is_start)
                self.continue_from(segment, connected_port)
        except NetworkError:
            # Whatever is beyond it cannot move, so see if a small turn is enough to reach it.
            tilt = (far - new_near).angle(direction)
            if tilt > MAX_TILT:
                raise
            self.set_axis(segment, new_near, far, is_start)

    def set_axis(self, segment: ifcopenshell.entity_instance, near: Vector, far: Vector, is_start: bool) -> None:
        self.plan.axes[segment] = (near, far) if is_start else (far, near)

    @contextmanager
    def attempt(self) -> Generator[None, None, None]:
        """Undo what is planned within this context if it fails."""
        axes, offsets, visited = self.plan.axes.copy(), self.plan.offsets.copy(), self.visited.copy()
        try:
            yield
        except NetworkError:
            self.plan.axes, self.plan.offsets, self.visited = axes, offsets, visited
            raise

    def get_mitre_offset(self, segment: ifcopenshell.entity_instance, previous: ifcopenshell.entity_instance) -> Vector:
        """How far a segment has to move for its axis to meet the axis of a segment it is mitred with."""
        points = intersect_line_line(*self.get_axis(segment), *self.get_axis(previous))
        if not points:
            port = next(p for p in tool.System.get_ports(segment) if get_connected_element(p) == previous)
            position = self.get_position(port)
            gap = PortGap(port, tool.System.get_connected_port(port), position, position)
            raise NetworkError(f"{get_name(segment)} is in line with the segment it is mitred with.", gap)
        return points[1] - points[0]

    def get_axis(self, segment: ifcopenshell.entity_instance) -> Axis:
        return self.plan.axes.get(segment) or tool.Model.get_flow_segment_axis(tool.Ifc.get_object(segment))

    def get_position(self, port: ifcopenshell.entity_instance) -> Vector:
        """The planned position of a port."""
        element = tool.System.get_port_relating_element(port)
        if axis := self.plan.axes.get(element):
            return axis[0 if port == MEPGenerator.get_segment_data(element).get("start_port") else 1].copy()
        return tool.System.get_port_world_position(port) + self.plan.offsets.get(element, Vector())


def get_name(element: ifcopenshell.entity_instance) -> str:
    return f"{element.is_a()}/{element.Name or 'Unnamed'}"


def get_connected_element(port: ifcopenshell.entity_instance) -> Union[ifcopenshell.entity_instance, None]:
    if connected_port := tool.System.get_connected_port(port):
        return tool.System.get_port_relating_element(connected_port)


def is_mitred(a: ifcopenshell.entity_instance, b: ifcopenshell.entity_instance) -> bool:
    """Whether two segments are cut where their axes meet, so that their ports are not in contact."""
    if not a.is_a("IfcFlowSegment") or not b.is_a("IfcFlowSegment"):
        return False
    return any(rel.RelatedElement == b for rel in a.ConnectedTo) or any(
        rel.RelatingElement == b for rel in a.ConnectedFrom
    )


def get_port_gaps(elements: list[ifcopenshell.entity_instance]) -> list[PortGap]:
    """Connections of elements whose ports are apart in the model as it is."""
    gaps: dict[frozenset[ifcopenshell.entity_instance], PortGap] = {}
    for element in elements:
        for port in tool.System.get_ports(element):
            connected_port = tool.System.get_connected_port(port)
            other = get_connected_element(port)
            if not other or getattr(port, "PredefinedType", None) == "WIRELESS":
                continue
            position, target = (tool.System.get_port_world_position(p) for p in (port, connected_port))
            if is_mitred(element, other):
                objs = [tool.Ifc.get_object(e) for e in (element, other)]
                points = all(objs) and intersect_line_line(
                    *(co for obj in objs for co in tool.Model.get_flow_segment_axis(obj))
                )
                is_apart = points and (points[0] - points[1]).length > GAP_TOLERANCE
            else:
                is_apart = (position - target).length > GAP_TOLERANCE
            if is_apart:
                gaps[frozenset((port, connected_port))] = PortGap(port, connected_port, position, target)
    return list(gaps.values())


class PortGapDecorator(tool.Blender.ViewportDecorator):
    """Marks connections that could not be maintained, until they are resolved."""

    draw_methods = (("draw", "POST_PIXEL"),)
    gaps: list[PortGap] = []

    @classmethod
    def show(cls, context: bpy.types.Context, gaps: list[PortGap]) -> None:
        cls.gaps = gaps
        if gaps:
            cls.install(context)
        else:
            cls.uninstall()
        tool.Blender.update_viewport()

    def draw(self, context: bpy.types.Context) -> None:
        color = tool.Blender.get_addon_preferences().decorator_color_error
        for gap in self.gaps:
            for point, radius in ((gap.position, 8), (gap.target, 4)):
                co = view3d_utils.location_3d_to_region_2d(context.region, context.region_data, point)
                if co:
                    draw_circle_2d(co, color, radius)


def keep_connected(context: bpy.types.Context, move_equipment: bool = False) -> None:
    """Make everything that is connected to the active element, and to other selected elements that were
    moved, follow. Raises a NetworkError and changes nothing if that is not possible."""
    active = tool.Ifc.get_entity(context.active_object)
    sources = [active]
    for obj in context.selected_objects:
        element = tool.Ifc.get_entity(obj)
        if element and element != active and element.is_a("IfcDistributionElement") and tool.Ifc.is_moved(obj):
            sources.append(element)
    context.view_layer.update()
    try:
        plan = ConnectionPlanner(sources, move_equipment).create_plan()
    except NetworkError as e:
        PortGapDecorator.show(context, [e.gap] if e.gap else [])
        raise
    for source in sources:
        tool.Model.sync_object_ifc_position(tool.Ifc.get_object(source))
        if source.is_a("IfcFlowSegment"):
            # Mitred joints of the source have to be recut as well.
            plan.recut.add(source)
    apply_network_plan(plan)
    PortGapDecorator.show(context, get_port_gaps([*sources, *plan.axes, *plan.offsets]))


class ValidateMEPConnections(bpy.types.Operator):
    bl_idname = "bim.validate_mep_connections"
    bl_label = "Validate MEP Connections"
    bl_description = "Select and highlight connected elements whose ports are apart"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(tool.Ifc.get())

    def execute(self, context):
        gaps = get_port_gaps([e for e in tool.Ifc.get().by_type("IfcDistributionElement") if tool.Ifc.get_object(e)])
        PortGapDecorator.show(context, gaps)
        if not gaps:
            self.report({"INFO"}, "All connected ports are in contact.")
            return {"FINISHED"}
        elements = {tool.System.get_port_relating_element(p) for gap in gaps for p in (gap.port, gap.connected_port)}
        objs = [obj for element in elements if (obj := tool.Ifc.get_object(element))]
        tool.Blender.set_objects_selection(context, objs[0], objs)
        largest = max((gap.position - gap.target).length for gap in gaps)
        self.report({"WARNING"}, f"{len(gaps)} connections are apart, by up to {largest:.3f} m.")
        return {"FINISHED"}
