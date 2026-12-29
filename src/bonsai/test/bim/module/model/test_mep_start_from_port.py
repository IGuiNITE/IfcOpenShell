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

from types import SimpleNamespace

import bpy
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.representation
import ifcopenshell.util.system
import pytest
from mathutils import Matrix, Vector

import bonsai.tool as tool
from bonsai.bim.module.model.mep_polyline import MEPPolylineOperator
from bonsai.bim.module.model.profile import DrawPolylineProfile
from test.bim.module.model.test_mep_slope import MEPNetwork

pytestmark = pytest.mark.model

CLICK = SimpleNamespace(type="LEFTMOUSE", value="RELEASE", ascii="")


class Operator(MEPPolylineOperator):
    is_slight_turn = staticmethod(DrawPolylineProfile.is_slight_turn)

    def __init__(self, relating_type):
        super().__init__()
        self.input_options = ["D", "A", "X", "Y", "Z"]
        self.input_ui = tool.Polyline.create_input_ui(input_options=self.input_options)
        self.snapping_points = [{"type": "Plane", "point": Vector(), "object": None}]
        self.relating_type = relating_type
        self.reports = []
        self.enable_mep()

    def report(self, level, message):
        self.reports.append(message)


class RunFromPort(MEPNetwork):
    def _port(self, element, co):
        distance = lambda port: (tool.System.get_port_world_position(port) - Vector(co)).length
        port = min(tool.System.get_ports(element), key=distance)
        assert distance(port) < 1e-3
        return port

    def _start(self, element, co, relating_type=None):
        props = tool.Model.get_polyline_props()
        props.insertion_polyline.clear()
        operator = Operator(relating_type or self.type)
        port = self._port(element, co)
        snap = next(s for s in operator.get_port_snaps(tool.Ifc.get_object(element)) if s.port == port)
        operator.hover_port(bpy.context, snap)
        operator.handle_inserting_polyline(bpy.context, CLICK)
        return operator

    def _finish(self, operator, *points):
        existing = set(self.file.by_type("IfcFlowSegment"))
        polyline = tool.Model.get_polyline_props().insertion_polyline[0]
        for co in points:
            point = polyline.polyline_points.add()
            point.x, point.y, point.z = co
        DrawPolylineProfile.create_profiles_from_polyline(operator, bpy.context)
        return [e for e in self.file.by_type("IfcFlowSegment") if e not in existing]

    def _connected(self, port):
        if port := tool.System.get_connected_port(port):
            return tool.System.get_port_relating_element(port)


class TestStartFromPort(RunFromPort):
    def test_going_straight_on_connects_directly(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        (segment,) = self._finish(self._start(main, (2, 0, 3)), (4, 0, 3))
        assert self._axis(segment) == [(2, 0, 3), (4, 0, 3)]
        assert self._connected(self._port(main, (2, 0, 3))) == segment
        assert self._assert_connected(main, segment) == 2

    def test_the_start_of_a_segment_can_be_continued(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        (segment,) = self._finish(self._start(main, (0, 0, 3)), (-2, 0, 3))
        assert self._connected(self._port(main, (0, 0, 3))) == segment
        assert self._assert_connected(main, segment) == 2

    @pytest.mark.parametrize("co", ((2, 0, 3), (0, 0, 3)))
    def test_an_angled_start_adds_a_bend(self, co):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        first, second = self._finish(self._start(main, co), (co[0], 2, 2.98), (co[0] + 2, 2, 2.96))
        bend = tool.System.find_bridging_fitting(main, first)
        assert bend
        assert self._assert_connected(bend) == 2
        assert second in tool.System.neighbours_at_ports(first)

    @pytest.mark.parametrize("is_mitred", (False, True))
    def test_the_arc_of_a_bend_between_touching_segments_is_drawn(self, is_mitred):
        self._create_type()
        if is_mitred:
            main, segment = self._draw((0, 0, 3), (2, 0, 3), (2, 2, 3))
            bend = self._bend(main, segment)
        else:
            (main,) = self._draw((0, 0, 3), (2, 0, 3))
            (segment,) = self._finish(self._start(main, (2, 0, 3)), (2, 2, 3))
            bend = tool.System.find_bridging_fitting(main, segment)
        obj = tool.Ifc.get_object(bend)
        # The radius of the axis is the inner radius of 0.2 and half the size of the pipe.
        middle = Vector((1.75, 0.25, 3)) + Vector((1, -1, 0)).normalized() * 0.25
        distances = [(obj.matrix_world @ v.co - middle).length for v in obj.data.vertices]
        assert sum(distance < 0.055 for distance in distances) >= 16
        body = ifcopenshell.util.representation.get_representation(bend, "Model", "Body")
        assert ifcopenshell.util.representation.resolve_representation(body).RepresentationType == "Tessellation"

    def test_too_little_room_for_a_bend_still_connects(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        operator = self._start(main, (2, 0, 3))
        (segment,) = self._finish(operator, (2, 0.1, 3))
        assert self._connected(self._port(main, (2, 0, 3))) == segment
        assert self._axis(main) == [(0, 0, 3), (2, 0, 3)]
        assert any("without a fitting" in report for report in operator.reports)

    def test_an_occupied_port_cannot_be_used(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        (segment,) = self._finish(self._start(main, (2, 0, 3)), (4, 0, 3))
        operator = self._start(main, (2, 0, 3))
        assert not operator.has_polyline_points()
        assert operator.source_port is None
        assert len(operator.reports) == 1
        assert self._connected(self._port(main, (2, 0, 3))) == segment

    def test_a_locked_plane_does_not_move_the_start_away_from_the_port(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        tool.Model.get_polyline_props().insertion_polyline.clear()
        operator = Operator(self.type)
        operator.tool_state.plane_method = "XY"
        operator.hover_port(bpy.context, operator.get_port_snaps(tool.Ifc.get_object(main))[0])
        operator.handle_inserting_polyline(bpy.context, CLICK)
        assert round(tool.Model.get_polyline_props().insertion_polyline[0].polyline_points[0].z, 4) == 3

    def test_removing_the_first_point_forgets_the_port(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        operator = self._start(main, (2, 0, 3))
        assert operator.source_port
        event = SimpleNamespace(type="BACK_SPACE", value="RELEASE", ascii="")
        operator.handle_inserting_polyline(bpy.context, event)
        assert operator.source_port is None

    def test_equipment(self):
        self._create_type()
        bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0, 0, 3))
        obj = bpy.context.active_object
        bpy.ops.bim.assign_class(ifc_class="IfcSanitaryTerminal", predefined_type="SINK", userdefined_type="")
        sink = tool.Ifc.get_entity(obj)
        bpy.context.scene.cursor.location = (0, 0, 2.9)
        tool.System.create_port_at_cursor(sink)
        first, second = self._finish(self._start(sink, (0, 0, 2.9)), (0, 0, 2), (2, 0, 2))
        assert self._connected(self._port(sink, (0, 0, 2.9))) == first
        assert self._axis(first)[0] == (0, 0, 2.9)


class TestInherit(RunFromPort):
    def test_the_type_of_the_segment(self):
        self._create_type()
        main_type = self.type
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        other_type = ifcopenshell.util.element.copy_deep(self.file, main_type)
        assert self._start(main, (2, 0, 3), other_type).relating_type == main_type
        tool.Model.get_model_props().mep_inherit_from_port = False
        assert self._start(main, (2, 0, 3), other_type).relating_type == other_type

    def test_systems_for_segments_and_the_bend(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        system = ifcopenshell.api.system.add_system(self.file, ifc_class="IfcDistributionSystem")
        ifcopenshell.api.system.assign_system(self.file, products=[main], system=system)
        first, second = self._finish(self._start(main, (2, 0, 3)), (2, 2, 3), (4, 2, 3))
        for element in (first, second, tool.System.find_bridging_fitting(main, first)):
            assert ifcopenshell.util.system.get_element_systems(element) == [system]

    @pytest.mark.parametrize("flow, opposite", (("SOURCE", "SINK"), ("SINK", "SOURCE")))
    def test_the_flow_direction_through_the_run(self, flow, opposite):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        self._port(main, (2, 0, 3)).FlowDirection = flow
        first, second = self._finish(self._start(main, (2, 0, 3)), (2, 2, 3), (4, 2, 3))
        bend = tool.System.find_bridging_fitting(main, first)
        for element in (bend, first, second):
            assert {p.FlowDirection for p in tool.System.get_ports(element)} == {flow, opposite}
        assert self._port(second, (4, 2, 3)).FlowDirection == flow

    def test_the_flow_direction_from_the_other_end(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        self._port(main, (0, 0, 3)).FlowDirection = "SINK"
        assert tool.System.get_port_flow(self._port(main, (2, 0, 3))) == "SOURCE"

    def test_ports_of_ducts_are_ignored_by_pipes(self):
        self._create_type(is_round=False)
        (duct,) = self._draw((0, 0, 3), (2, 0, 3))
        pipe_type = self.file.create_entity("IfcPipeSegmentType", PredefinedType="RIGIDSEGMENT")
        assert not Operator(pipe_type).get_port_snaps(tool.Ifc.get_object(duct))
        assert len(Operator(self.type).get_port_snaps(tool.Ifc.get_object(duct))) == 2


class TestAlignToSource(RunFromPort):
    def _align(self, mouse, slope_mode="FREE"):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        tool.Model.get_model_props().mep_slope_mode = slope_mode
        operator = self._start(main, (2, 0, 3))
        mouse_point = tool.Model.get_polyline_props().snap_mouse_point[0]
        mouse_point.x, mouse_point.y, mouse_point.z = mouse
        operator.snapping_points = [{"type": "Plane"}]
        operator.refresh_slope(bpy.context)
        operator.align_to_source(bpy.context)
        return [round(co, 3) + 0.0 for co in (mouse_point.x, mouse_point.y, mouse_point.z)]

    def test_a_mouse_close_to_the_axis_is_aligned(self):
        x, y, z = self._align((4, 0.1, 3))
        assert (y, z) == (0, 3)
        assert x > 4

    def test_a_mouse_away_from_the_axis_is_free(self):
        assert self._align((4, 1, 3)) == [4, 1, 3]

    def test_the_slope_is_kept(self):
        x, y, z = self._align((12, 0.5, 3), slope_mode="DOWN")
        assert y == 0
        assert z == pytest.approx(2.9, abs=0.001)


class TestFindPort(RunFromPort):
    """Look at the XY plane from above, with 100 pixels per metre and the origin in the middle."""

    def _find(self, elements, mouse):
        region = SimpleNamespace(width=1000, height=1000)
        rv3d = SimpleNamespace(
            perspective_matrix=Matrix.Diagonal((0.2, 0.2, -0.01, 1)),
            view_matrix=Matrix.Translation((0, 0, -10)),
        )
        operator = Operator(self.type)
        operator.objs_2d_bbox = [(tool.Ifc.get_object(e), [0, 1000, 0, 1000]) for e in elements]
        snap = operator.find_port(SimpleNamespace(region=region, region_data=rv3d), mouse)
        return snap and snap.port

    def test_the_port_near_the_mouse(self):
        self._create_type()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        assert self._find([main], (705, 495)) == self._port(main, (2, 0, 3))
        assert self._find([main], (600, 500)) is None

    def test_the_top_of_a_riser_seen_in_plan(self):
        self._create_type()
        (riser,) = self._draw((0, 0, 0), (0, 0, 3))
        assert self._find([riser], (500, 500)) == self._port(riser, (0, 0, 3))

    def test_a_free_port_wins_over_an_occupied_one(self):
        self._create_type()
        upper, lower = self._draw((0, 0, 3), (0, 0, 2), (0, 0, 1))
        assert self._find([upper, lower], (500, 500)) == self._port(upper, (0, 0, 3))
