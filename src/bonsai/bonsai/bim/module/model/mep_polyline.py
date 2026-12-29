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

"""Draw runs of pipe and duct segments that start from an existing port or segment."""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, degrees, pi, radians, sin
from typing import TYPE_CHECKING, Any, Literal, Optional, Union

import bpy
import ifcopenshell
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.system
from bpy_extras import view3d_utils
from mathutils import Vector
from mathutils.geometry import intersect_line_line

import bonsai.tool as tool
from bonsai.bim.helper import get_enum_items
from bonsai.bim.module.model.polyline import SlopedPolylineOperator

if TYPE_CHECKING:
    from bonsai.bim.module.model.mep_junction import BranchJunction
    from bonsai.bim.module.model.mep_routing import RoutingPreferences
    from bonsai.bim.module.model.prop import BIMModelProperties

OPPOSITE_FLOW = {"SOURCE": "SINK", "SINK": "SOURCE"}


@dataclass
class PortSnap:
    port: ifcopenshell.entity_instance
    obj: bpy.types.Object
    point: Vector
    is_free: bool


@dataclass
class BranchSnap:
    segment: ifcopenshell.entity_instance
    obj: bpy.types.Object
    point: Vector


class MEPPolylineOperator(SlopedPolylineOperator):
    """Polyline operator that can start a run from the free port of an existing element,
    or branch off the middle of an existing segment."""

    # In pixels.
    PORT_SNAP_DISTANCE = 15
    # The first leg is drawn straight on from the port if the mouse is within this angle.
    ALIGNMENT_ANGLE = radians(10)
    # Smaller turns than this are connected without a bend.
    MIN_BEND_ANGLE = radians(5)
    # Deviation from the allowed angles that is not reported, e.g. because of a slope.
    ANGLE_TOLERANCE = radians(2)

    relating_type: Union[ifcopenshell.entity_instance, None]

    def __init__(self):
        super().__init__()
        self.is_mep = False
        self.hovered_port: Optional[PortSnap] = None
        self.source_port: Union[ifcopenshell.entity_instance, None] = None
        self.source_direction: Optional[Vector] = None
        self.port_cache: dict[str, list[PortSnap]] = {}
        self.hovered_branch: Optional[BranchSnap] = None
        self.source_segment: Union[ifcopenshell.entity_instance, None] = None
        self.source_point: Optional[Vector] = None
        self.branch_cache: dict[str, bool] = {}
        self.routing_cache: Optional[tuple[tuple[int, ...], RoutingPreferences]] = None

    def enable_mep(self) -> None:
        self.is_mep = True
        self.enable_slope()

    # Snapping

    def handle_mouse_move(
        self, context: bpy.types.Context, event: bpy.types.Event, should_round: bool = False
    ) -> Union[None, set[Literal["RUNNING_MODAL"]]]:
        result = super().handle_mouse_move(context, event, should_round)
        if not self.is_mep or self.tool_state.is_input_on or event.type not in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            return result
        if self.has_polyline_points():
            if not self.restrict_angle(context):
                self.align_to_source(context)
        else:
            mouse = (event.mouse_region_x, event.mouse_region_y)
            self.hover_port(context, self.find_port(context, mouse))
            self.hover_branch(context, None if self.hovered_port else self.find_branch(context, mouse))
        return result

    def find_port(self, context: bpy.types.Context, mouse: tuple[float, float]) -> Optional[PortSnap]:
        """The port under the mouse, or the one closest to the viewer if several overlap on screen."""
        region, rv3d = context.region, context.region_data
        margin = self.PORT_SNAP_DISTANCE
        candidates = []
        for obj, (min_x, max_x, min_y, max_y) in self.objs_2d_bbox:
            if not (min_x - margin <= mouse[0] <= max_x + margin and min_y - margin <= mouse[1] <= max_y + margin):
                continue
            for snap in self.get_port_snaps(obj):
                co = view3d_utils.location_3d_to_region_2d(region, rv3d, snap.point)
                if co and (distance := (co - Vector(mouse)).length) <= margin:
                    depth = -(rv3d.view_matrix @ snap.point).z
                    # Ports within a few pixels, such as both ends of a riser seen in plan, are told apart by depth.
                    # A free port is preferred over the occupied one it may be next to.
                    candidates.append((round(distance / 5), not snap.is_free, depth, snap))
        return min(candidates, key=lambda c: c[:3])[3] if candidates else None

    def get_port_snaps(self, obj: bpy.types.Object) -> list[PortSnap]:
        if obj.name not in self.port_cache:
            element = tool.Ifc.get_entity(obj)
            self.port_cache[obj.name] = (
                [
                    PortSnap(
                        port, obj, tool.System.get_port_world_position(port), not tool.System.get_connected_port(port)
                    )
                    for port in tool.System.get_ports(element)
                    if self.is_compatible_port(port)
                ]
                if element and element.is_a("IfcDistributionElement")
                else []
            )
        return self.port_cache[obj.name]

    def is_compatible_port(self, port: ifcopenshell.entity_instance) -> bool:
        # In IFC2X3 there is no PredefinedType
        port_type = getattr(port, "PredefinedType", None)
        return port_type not in {"CABLE", "CABLECARRIER", "DUCT", "PIPE", "WIRELESS"} or (
            port_type == tool.System.get_port_predefined_type(self.relating_type)
        )

    def hover_port(self, context: bpy.types.Context, snap: Optional[PortSnap]) -> None:
        self.hovered_port = snap
        if not snap:
            return
        self.set_snap(context, "Port" if snap.is_free else "Occupied Port", snap)

    def set_snap(self, context: bpy.types.Context, snap_type: str, snap: Union[PortSnap, BranchSnap]) -> None:
        self.snapping_points = [
            {"point": snap.point, "type": snap_type, "object": snap.obj},
            *(point for point in self.snapping_points if point["type"] not in {"Port", "Occupied Port", "Branch"}),
        ]
        tool.Snap.update_snapping_point(snap.point, snap_type, snap.obj)
        tool.Snap.clear_snapping_ref()
        self.refresh_slope(context)

    def find_branch(self, context: bpy.types.Context, mouse: tuple[float, float]) -> Optional[BranchSnap]:
        """The point on the axis of the segment under the mouse."""
        region, rv3d = context.region, context.region_data
        margin = self.PORT_SNAP_DISTANCE
        ray_start = view3d_utils.region_2d_to_origin_3d(region, rv3d, mouse)
        ray_end = ray_start + view3d_utils.region_2d_to_vector_3d(region, rv3d, mouse)
        view_x_axis = rv3d.view_matrix.to_3x3().row[0].normalized()
        candidates = []
        for obj, (min_x, max_x, min_y, max_y) in self.objs_2d_bbox:
            if not (min_x - margin <= mouse[0] <= max_x + margin and min_y - margin <= mouse[1] <= max_y + margin):
                continue
            if not self.can_branch_off(obj):
                continue
            start, end = tool.Model.get_flow_segment_axis(obj)
            # There is no intersection if the segment is seen end on.
            if not (points := intersect_line_line(start, end, ray_start, ray_end)):
                continue
            point = points[0]
            if not 0 < (point - start).dot(end - start) < (end - start).length_squared:
                continue
            co = view3d_utils.location_3d_to_region_2d(region, rv3d, point)
            edge = view3d_utils.location_3d_to_region_2d(
                region, rv3d, point + view_x_axis * max(obj.dimensions.x, obj.dimensions.y) / 2
            )
            if not co or not edge:
                continue
            distance, radius = (co - Vector(mouse)).length, (edge - co).length
            if distance <= max(margin, radius):
                depth = -(rv3d.view_matrix @ point).z
                candidates.append((distance > radius, depth, BranchSnap(tool.Ifc.get_entity(obj), obj, point)))
        return min(candidates, key=lambda c: c[:2])[2] if candidates else None

    def can_branch_off(self, obj: bpy.types.Object) -> bool:
        if obj.name not in self.branch_cache:
            element = tool.Ifc.get_entity(obj)
            self.branch_cache[obj.name] = bool(
                element
                and element.is_a("IfcFlowSegment")
                and (element_type := ifcopenshell.util.element.get_type(element))
                and element_type.is_a() == self.relating_type.is_a()
                and tool.System.has_parametric_body(element)
                and not tool.Array.is_array_child(element)
            )
        return self.branch_cache[obj.name]

    def hover_branch(self, context: bpy.types.Context, snap: Optional[BranchSnap]) -> None:
        self.hovered_branch = snap
        if snap:
            self.set_snap(context, "Branch", snap)

    def align_to_source(self, context: bpy.types.Context) -> None:
        """Suggest to continue straight on from the port when the mouse is close to its direction."""
        polyline_points = tool.Model.get_polyline_props().insertion_polyline[0].polyline_points
        if self.source_direction is None or len(polyline_points) != 1:
            return
        if self.tool_state.lock_axis or self.snapping_points[0]["type"] not in {"Plane", "Axis"}:
            return
        start = Vector((polyline_points[0].x, polyline_points[0].y, polyline_points[0].z))
        mouse_point = tool.Model.get_polyline_props().snap_mouse_point[0]
        offset = Vector((mouse_point.x, mouse_point.y, mouse_point.z)) - start
        direction = self.source_direction.copy()
        if self.tool_state.slope is not None:
            # The slope sets the elevation, so only the direction in plan can be suggested.
            direction.z = offset.z = 0
        if direction.length < 1e-3 or offset.length < 1e-3 or offset.angle(direction) > self.ALIGNMENT_ANGLE:
            return
        point = start + direction.normalized() * self.input_ui.get_number_value("D")
        mouse_point.x, mouse_point.y, mouse_point.z = point
        self.refresh_slope(context)

    # Routing preferences

    def get_systems(self) -> list[ifcopenshell.entity_instance]:
        """The systems that new segments become a part of."""
        source = self.source_segment
        if self.source_port:
            source = tool.System.get_port_relating_element(self.source_port)
        if source:
            return ifcopenshell.util.system.get_element_systems(source)
        system = tool.System.get_active_system()
        return [system] if system and tool.Model.get_model_props().mep_use_active_system else []

    def get_routing(self) -> RoutingPreferences:
        # lazy import to avoid circular import errors
        from bonsai.bim.module.model.mep_routing import RoutingPreferences

        systems = self.get_systems()
        key = (self.relating_type.id(), *(system.id() for system in systems))
        if not self.routing_cache or self.routing_cache[0] != key:
            self.routing_cache = (key, RoutingPreferences([self.relating_type], systems))
        return self.routing_cache[1]

    def get_previous_direction(self, points: list[Vector]) -> Optional[Vector]:
        if len(points) > 1:
            return points[-1] - points[-2]
        if self.source_segment:
            start, end = tool.Model.get_flow_segment_axis(tool.Ifc.get_object(self.source_segment))
            return end - start
        return self.source_direction

    def get_allowed_turns(self, is_first: bool) -> list[float]:
        """The angles in radians by which the next segment may turn, or an empty list if there is no limit."""
        angles = self.get_routing().angles
        if not angles or not tool.Model.get_model_props().mep_restrict_angles:
            return []
        if is_first and self.source_segment:
            # Branches may go either way along the main.
            return [radians(a) for angle in angles for a in {angle, 180 - angle}]
        return [0, *(radians(angle) for angle in angles)]

    def restrict_angle(self, context: bpy.types.Context) -> bool:
        """Turn the next segment to the closest allowed angle. Returns whether there is a limit."""
        points = self.get_polyline_points()
        previous = self.get_previous_direction(points)
        turns = self.get_allowed_turns(len(points) == 1)
        if previous is None or not turns:
            return False
        if self.tool_state.lock_axis or self.snapping_points[0]["type"] not in {"Plane", "Axis"}:
            return True
        mouse_point = tool.Model.get_polyline_props().snap_mouse_point[0]
        offset = Vector((mouse_point.x, mouse_point.y, mouse_point.z)) - points[-1]
        if self.tool_state.slope is not None:
            # The slope sets the elevation, so only the direction in plan can be restricted.
            previous.z = offset.z = 0
        if previous.length < 1e-3 or offset.length < 1e-3:
            return True
        previous.normalize()
        angle = previous.angle(offset)
        turn = min(turns, key=lambda a: abs(a - angle))
        lateral = offset - previous * offset.dot(previous)
        if lateral.length < 1e-6:
            # Turn within the plan, or towards the X axis from a riser.
            lateral = Vector((-previous.y, previous.x, 0)) if previous.to_2d().length > 1e-3 else Vector((1, 0, 0))
        direction = previous * cos(turn) + lateral.normalized() * sin(turn)
        point = points[-1] + direction * offset.length
        mouse_point.x, mouse_point.y, mouse_point.z = point
        self.refresh_slope(context)
        return True

    def report_angle(self) -> None:
        """Warn if the last segment was snapped or typed to an angle that is not allowed."""
        points = self.get_polyline_points()
        turns = self.get_allowed_turns(len(points) == 2)
        previous = self.get_previous_direction(points[:-1])
        if not turns or previous is None:
            return
        direction = points[-1] - points[-2]
        if self.tool_state.slope is not None and previous.to_2d().length > 1e-3 and direction.to_2d().length > 1e-3:
            previous, direction = previous.to_2d(), direction.to_2d()
        if previous.length < 1e-3 or direction.length < 1e-3:
            return
        angle = previous.angle(direction)
        if min(abs(angle - turn) for turn in turns) > self.ANGLE_TOLERANCE:
            self.report({"WARNING"}, f"The routing preferences do not allow a turn of {degrees(angle):.1f} degrees.")

    @staticmethod
    def get_polyline_points() -> list[Vector]:
        polylines = tool.Model.get_polyline_props().insertion_polyline
        return [Vector((p.x, p.y, p.z)) for p in polylines[0].polyline_points] if polylines else []

    def add_preferred_elbow(self, profile1: dict[str, Any], profile2: dict[str, Any]) -> bool:
        """Connect two new segments with a fitting if the routing preferences have one. Otherwise they are mitred."""
        # lazy import to avoid circular import errors
        from bonsai.bim.module.model.mep import MEPGenerator
        from bonsai.bim.module.model.mep_routing import JunctionError, add_elbow

        if not self.is_mep or not self.get_routing().has_elbows:
            return False
        for profile in (profile1, profile2):
            MEPGenerator().setup_ports(profile["obj"])
        try:
            add_elbow(*(tool.Ifc.get_entity(p["obj"]) for p in (profile1, profile2)), self.get_routing())
        except JunctionError as e:
            self.report({"WARNING"}, f"Connected without a fitting. {e}")
            return False
        return True

    # Starting from a port

    def handle_inserting_polyline(self, context: bpy.types.Context, event: bpy.types.Event) -> None:
        had_points = self.has_polyline_points()
        total_points = len(self.get_polyline_points())
        is_click = not self.tool_state.is_input_on and event.value == "RELEASE" and event.type == "LEFTMOUSE"
        can_start = self.is_mep and is_click and not had_points
        # Another snap may have been picked instead of the port or branch.
        snap_type = self.snapping_points[0]["type"] if can_start else None
        snap = self.hovered_port if snap_type in {"Port", "Occupied Port"} else None
        branch = self.hovered_branch if snap_type == "Branch" else None
        if snap and not snap.is_free:
            self.report({"WARNING"}, "This port is already connected. Start from a free port instead.")
            return
        super().handle_inserting_polyline(context, event)
        if snap and self.has_polyline_points():
            self.start_from_port(context, snap)
        elif branch and self.has_polyline_points():
            self.start_from_branch(branch)
        elif had_points and not self.has_polyline_points():
            self.source_port = self.source_direction = None
            self.source_segment = self.source_point = None
        elif self.is_mep and had_points and len(self.get_polyline_points()) > total_points:
            self.report_angle()

    def start_from_port(self, context: bpy.types.Context, snap: PortSnap) -> None:
        self.source_port = snap.port
        self.source_direction = tool.System.get_port_direction(snap.port)
        self.hovered_port = None
        self.move_start(snap.point)
        self.inherit_type(tool.System.get_port_segment_type(snap.port))

    def start_from_branch(self, snap: BranchSnap) -> None:
        self.source_segment = snap.segment
        self.source_point = snap.point
        self.hovered_branch = None
        self.move_start(snap.point)
        self.inherit_type(ifcopenshell.util.element.get_type(snap.segment))

    def move_start(self, co: Vector) -> None:
        # A locked plane would otherwise move the point away from the port or segment.
        point = tool.Model.get_polyline_props().insertion_polyline[0].polyline_points[0]
        point.x, point.y, point.z = point.position = co

    def inherit_type(self, source_type: Union[ifcopenshell.entity_instance, None]) -> None:
        props: BIMModelProperties = tool.Model.get_model_props()
        if not props.mep_inherit_from_port:
            return
        if not source_type or source_type == self.relating_type or source_type.is_a() != self.relating_type.is_a():
            return
        self.relating_type = source_type
        # Also update the tool settings, so that they and the preview show the type that is being drawn.
        # Types may be hidden by the segment types of the active system.
        type_ids = {item[0] for item in get_enum_items(props, "relating_type_id", bpy.context)}
        if props.ifc_class == source_type.is_a() and str(source_type.id()) in type_ids:
            props.relating_type_id = str(source_type.id())
        self.report({"INFO"}, f"Continuing with {source_type.is_a()}/{source_type.Name}.")

    # Connecting the new run

    def connect_run(self, profiles: list[dict[str, Any]]) -> None:
        """Connect the new segments to the port or segment they were started from, and assign their systems."""
        elements = [tool.Ifc.get_entity(profile["obj"]) for profile in profiles]
        if self.source_port:
            flow = tool.System.get_port_flow(self.source_port)
            self.connect_to_port(profiles)
            port = self.source_port
        elif self.source_segment and (junction := self.connect_to_segment(elements[0])):
            flow = junction.branch_flow
            port = junction.fitting_port
        else:
            flow = None
            # The run is followed from the free end of the first segment.
            port = next((p for p in tool.System.get_ports(elements[0]) if tool.System.get_connected_port(p)), None)
        run = tool.System.get_run(port) if port else []
        if flow in OPPOSITE_FLOW:
            tool.System.set_run_flow(port, flow, run)
        elements.extend(element for element in run if element not in elements)
        for system in self.get_systems():
            assignable = [e for e in elements if ifcopenshell.util.system.is_assignable(e, system)]
            if assignable:
                ifcopenshell.api.system.assign_system(tool.Ifc.get(), products=assignable, system=system)

    def connect_to_segment(self, segment: ifcopenshell.entity_instance) -> Union[BranchJunction, None]:
        # lazy import to avoid circular import errors
        from bonsai.bim.module.model.mep_junction import BranchJunction
        from bonsai.bim.module.model.mep_routing import JunctionError, RoutingPreferences

        host_type = ifcopenshell.util.element.get_type(self.source_segment)
        preferences = RoutingPreferences([host_type, self.relating_type], self.get_systems())
        try:
            junction = BranchJunction(self.source_segment, self.source_point, segment, preferences)
        except JunctionError as e:
            self.report({"WARNING"}, f"Drawn without connecting it to the existing segment. {e}")
            return None
        junction.create()
        for warning in junction.warnings:
            self.report({"WARNING"}, warning)
        return junction

    def connect_to_port(self, profiles: list[dict[str, Any]]) -> None:
        # lazy import to avoid circular import errors
        from bonsai.bim.module.model.mep_routing import JunctionError, RoutingPreferences, add_elbow, add_reducer

        source_element = tool.System.get_port_relating_element(self.source_port)
        segment = tool.Ifc.get_entity(profiles[0]["obj"])
        start = profiles[0]["coords"][0]
        ports = [port for port in tool.System.get_ports(segment) if not tool.System.get_connected_port(port)]
        start_port = min(ports, key=lambda p: (tool.System.get_port_world_position(p) - start).length)
        source_type = ifcopenshell.util.element.get_type(source_element)
        if source_element.is_a("IfcFlowSegment") and source_type and self.source_direction is not None:
            angle = self.source_direction.angle(profiles[0]["coords"][1] - start)
            preferences = RoutingPreferences([self.relating_type, source_type], self.get_systems())
            is_same_type = source_type == self.relating_type
            try:
                if is_same_type and self.MIN_BEND_ANGLE < angle < pi - self.MIN_BEND_ANGLE:
                    add_elbow(source_element, segment, preferences)
                    return
                if not is_same_type and angle < self.MIN_BEND_ANGLE:
                    add_reducer(source_element, segment, preferences)
                    return
            except JunctionError as e:
                self.report({"WARNING"}, f"Connected without a fitting. {e}")
        ifcopenshell.api.system.connect_port(tool.Ifc.get(), port1=self.source_port, port2=start_port)
