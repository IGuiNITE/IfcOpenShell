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

import json
from math import cos, radians, sin
from types import MethodType
from unittest.mock import MagicMock

import bpy
import ifcopenshell.api.material
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.representation
import ifcopenshell.util.system
import pytest
from ifcopenshell.util.shape_builder import ShapeBuilder
from mathutils import Euler, Matrix, Vector

import bonsai.core.root
import bonsai.tool as tool
from bonsai.bim.helper import get_enum_items
from bonsai.bim.module.model.data import AuthoringData
from bonsai.bim.module.model.mep_routing import RoutingPreferences, get_fitting_legs, get_fitting_placement
from bonsai.bim.module.system.data import RoutingData
from bonsai.bim.module.system.routing import parse_angles
from bonsai.bim.module.system.ui import BIM_PT_routing_preferences
from test.bim.module.model.test_mep_branch_junction import Branch

pytestmark = pytest.mark.model


def turn(angle):
    return Vector((cos(radians(angle)), sin(radians(angle)), 0))


class Library(Branch):
    def _library_type(self, name, legs, is_oriented=True, offset=(0, 0, 0)):
        """A fitting type with a leg from ``offset`` for every (direction, length, radius)."""
        obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        fitting_type = bonsai.core.root.assign_class(
            tool.Ifc,
            tool.Collector,
            tool.Root,
            obj=obj,
            ifc_class=self.type.is_a().replace("Segment", "Fitting"),
            predefined_type="JUNCTION" if len(legs) == 3 else "BEND",
            should_add_representation=False,
        )
        builder = ShapeBuilder(self.file)
        items = []
        for direction, length, radius in legs:
            direction = Vector(direction).normalized()
            profile = self.file.create_entity("IfcCircleProfileDef", ProfileType="AREA", Radius=radius)
            items.append(
                builder.extrude(
                    profile,
                    length,
                    position=offset,
                    position_z_axis=direction,
                    position_x_axis=direction.orthogonal(),
                )
            )
            rotation = Vector((0, 0, 1)).rotation_difference(direction).to_matrix().to_4x4()
            port = ifcopenshell.api.system.add_port(self.file, element=fitting_type)
            port.PredefinedType = "PIPE"
            matrix = Matrix.Translation(Vector(offset) + direction * length)
            tool.Model.edit_element_placement(port, matrix @ rotation if is_oriented else matrix)
        body = ifcopenshell.util.representation.get_context(self.file, "Model", "Body", "MODEL_VIEW")
        tool.Model.replace_object_ifc_representation(body, obj, builder.get_representation(body, items))
        return fitting_type

    def _elbow(self, angle=90, **kwargs):
        return self._library_type(f"Elbow {angle}", [(-turn(0), 0.08, 0.05), (turn(angle), 0.08, 0.05)], **kwargs)

    def _segment_type(self, name, radius):
        segment_type = ifcopenshell.api.root.create_entity(
            self.file, ifc_class="IfcPipeSegmentType", predefined_type="RIGIDSEGMENT", name=name
        )
        obj = bpy.data.objects.new(name, None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(segment_type, obj)
        profile = self.file.create_entity("IfcCircleProfileDef", ProfileType="AREA", Radius=radius)
        profile_set = ifcopenshell.api.material.add_material_set(self.file, set_type="IfcMaterialProfileSet")
        material = self.file.by_type("IfcMaterial")[0]
        ifcopenshell.api.material.add_profile(self.file, profile_set=profile_set, material=material, profile=profile)
        ifcopenshell.api.material.assign_material(
            self.file, products=[segment_type], type="IfcMaterialProfileSet", material=profile_set
        )
        return segment_type

    def _system(self, predefined_type="SEWAGE"):
        system = ifcopenshell.api.system.add_system(self.file, ifc_class="IfcDistributionSystem")
        system.PredefinedType = predefined_type
        return system

    def _prefer(self, element, *fittings, **kwargs):
        data = {"angles": [], "bend_radius": None, "bend_length": None, "segment_types": [], **kwargs}
        data["fittings"] = [
            dict(zip(("fitting_type", "segment_type", "other_segment_type"), (*row, None, None)))
            for row in (f if isinstance(f, tuple) else (f,) for f in fittings)
        ]
        tool.System.set_routing_preferences(element, data)

    def _operator(self, relating_type=None):
        from test.bim.module.model.test_mep_start_from_port import Operator

        tool.Model.get_polyline_props().insertion_polyline.clear()
        tool.Model.get_polyline_props().insertion_polyline.add()
        return Operator(relating_type or self.type)

    def _draw_run(self, *points, operator=None):
        operator = operator or self._operator()
        return self._finish(operator, *points)

    def _fitting(self, a, b):
        return tool.System.find_bridging_fitting(a, b)


class TestPreferences(Library):
    def test_they_are_stored_and_read_back(self):
        self._create_type()
        elbow = self._elbow()
        other = self._segment_type("DN40", 0.02)
        self._prefer(self.type, (elbow, None, other), angles=[45, 90], bend_radius=0.1, bend_length=0.02)
        data = tool.System.get_routing_preferences(self.type)
        assert data["angles"] == [45, 90]
        assert data["bend_radius"] == pytest.approx(0.1)
        assert data["bend_length"] == pytest.approx(0.02)
        assert data["fittings"] == [{"fitting_type": elbow, "segment_type": None, "other_segment_type": other}]

    def test_empty_preferences_leave_nothing_behind(self):
        self._create_type()
        self._prefer(self.type, angles=[45])
        self._prefer(self.type)
        assert tool.System.get_routing_preferences(self.type) is None
        assert not ifcopenshell.util.element.get_psets(self.type)

    def test_removed_types_are_skipped(self):
        self._create_type()
        self._prefer(self.type, self._elbow(), angles=[45])
        pset = ifcopenshell.util.element.get_pset(self.type, "BBIM_RoutingPreferences")
        data = json.loads(pset["Data"])
        data["fittings"].append({"fitting_type": "3Ag0kXqNz3VeKZx1vY9b2T"})
        data["fittings"].append({**data["fittings"][0], "segment_type": "3Ag0kXqNz3VeKZx1vY9b2T"})
        ifcopenshell.api.pset.edit_pset(
            self.file, pset=self.file.by_id(pset["id"]), properties={"Data": json.dumps(data)}
        )
        assert len(tool.System.get_routing_preferences(self.type)["fittings"]) == 1

    def test_systems_take_precedence_over_types(self):
        self._create_type()
        system = self._system()
        by_type, by_system = self._elbow(), self._elbow()
        self._prefer(self.type, by_type, angles=[30], bend_radius=0.1)
        self._prefer(system, by_system, angles=[45])
        preferences = RoutingPreferences([self.type], [system])
        assert preferences.angles == [45]
        assert preferences.bend_radius == pytest.approx(0.1)
        assert preferences.get_fitting_types(self.type, self.type) == [by_system, by_type]

    def test_fittings_are_picked_by_size(self):
        self._create_type()
        small = self._segment_type("DN40", 0.02)
        elbow, small_elbow, reducer, tee = (self._elbow() for _ in range(4))
        ifcopenshell.api.system.add_port(self.file, element=tee)
        system = self._system()
        self._prefer(
            system, (elbow, self.type), (small_elbow, small), (reducer, self.type, small), (tee, self.type, small)
        )
        preferences = RoutingPreferences([self.type], [system])
        assert preferences.get_fitting_types(self.type, self.type) == [elbow]
        assert preferences.get_fitting_types(small, small) == [small_elbow]
        assert preferences.get_fitting_types(self.type, small) == [reducer, tee]
        # A tee cannot be used the other way around.
        assert preferences.get_fitting_types(small, self.type) == [reducer]


class TestFittingLegs(Library):
    def test_the_point_where_the_axes_meet(self):
        self._create_type()
        center, legs = get_fitting_legs(self._elbow(offset=(1, 2, 3)))
        assert (center - Vector((1, 2, 3))).length < 1e-5
        assert len(legs) == 2

    def test_ports_without_an_orientation(self):
        self._create_type()
        center, legs = get_fitting_legs(self._elbow(is_oriented=False))
        assert center.length < 1e-5
        assert {tuple(round(co, 3) + 0.0 for co in leg.direction) for leg in legs} == {(-1, 0, 0), (0, 1, 0)}

    def test_ports_that_cannot_be_used(self):
        self._create_type()
        assert get_fitting_legs(self._elbow(is_oriented=False, offset=(1, 2, 3))) is None
        assert get_fitting_legs(self.file.create_entity("IfcPipeFittingType", PredefinedType="BEND")) is None

    @pytest.mark.parametrize("rotation", ((0, 0, 0), (1, 2, 3), (3.1, 0, 0)))
    def test_it_is_rotated_to_the_segments(self, rotation):
        self._create_type()
        wye = self._library_type(
            "Wye", [(-turn(0), 0.1, 0.05), (turn(0), 0.15, 0.05), (turn(45), 0.2, 0.05)], offset=(1, 0, 0)
        )
        rotation = Euler(rotation).to_matrix()
        directions = [rotation @ d for d in (turn(0), turn(45), -turn(0))]
        placement = get_fitting_placement(wye, Vector((5, 6, 7)), directions)
        assert placement.lengths == pytest.approx([0.15, 0.2, 0.1])
        ports = [placement.matrix @ leg.position for leg in get_fitting_legs(wye)[1]]
        for direction, length in zip(directions, placement.lengths):
            assert min((port - Vector((5, 6, 7)) - direction * length).length for port in ports) < 1e-4

    def test_another_angle_does_not_fit(self):
        self._create_type()
        assert get_fitting_placement(self._elbow(45), Vector(), [-turn(0), turn(90)]) is None
        assert get_fitting_placement(self._elbow(90), Vector(), [-turn(0), turn(90), turn(0)]) is None


class TestElbows(Library):
    def test_library_elbows_between_new_segments(self):
        self._create_type()
        elbow_90, elbow_45 = self._elbow(90), self._elbow(45)
        self._prefer(self.type, elbow_90, elbow_45)
        a, b, c = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 4, 3))
        first, second = self._fitting(a, b), self._fitting(b, c)
        assert ifcopenshell.util.element.get_type(first) == elbow_90
        assert ifcopenshell.util.element.get_type(second) == elbow_45
        assert self._assert_connected(first, second) == 4
        assert self._axis(a) == [(0, 0, 3), (1.92, 0, 3)]
        assert self._axis(b) == [(2, 0.08, 3), (2, 1.92, 3)]

    def test_generated_bends(self):
        self._create_type()
        self._prefer(self.type, bend_radius=0.05, bend_length=0.02)
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3))
        assert self._assert_connected(self._fitting(a, b)) == 2
        assert self._axis(a)[1] == (1.88, 0, 3)

    def test_without_preferences_segments_are_mitred(self):
        self._create_type()
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3))
        assert not self.file.by_type("IfcFlowFitting")
        assert b in tool.System.neighbours_at_ports(a)

    def test_too_little_room_is_reported(self):
        self._create_type()
        self._prefer(self.type, self._elbow())
        operator = self._operator()
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 0.05, 3), operator=operator)
        assert not self.file.by_type("IfcFlowFitting")
        assert b in tool.System.neighbours_at_ports(a)
        assert any("without a fitting" in report for report in operator.reports)

    def test_from_a_port(self):
        self._create_type()
        elbow = self._elbow()
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        self._prefer(self.type, elbow)
        first, second = self._finish(self._start(main, (2, 0, 3)), (2, 2, 3), (4, 2, 3))
        fittings = [self._fitting(main, first), self._fitting(first, second)]
        assert {ifcopenshell.util.element.get_type(fitting) for fitting in fittings} == {elbow}
        assert self._assert_connected(*fittings) == 4

    def test_a_sloped_run_from_a_riser(self):
        self._create_type()
        (riser,) = self._draw((0, 0, 0), (0, 0, 3))
        self._prefer(self.type, self._elbow())
        (segment,) = self._finish(self._start(riser, (0, 0, 3)), (4, 0, 2.92))
        assert self._fitting(riser, segment)


class TestTees(Library):
    def test_a_library_tee(self):
        self._create_type()
        legs = [(-turn(0), 0.12, 0.05), (turn(0), 0.12, 0.05), (turn(90), 0.1, 0.05)]
        tee_type = self._library_type("Tee", legs)
        self._prefer(self.type, tee_type)
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        tee, far, (branch,) = self._branch(host, (1, 0, 3), (1, -2, 3))
        assert ifcopenshell.util.element.get_type(tee) == tee_type
        assert self._assert_connected(tee) == 3
        assert self._axis(host)[1] == (0.88, 0, 3)
        assert self._axis(far)[0] == (1.12, 0, 3)
        assert self._axis(branch)[0] == (1, -0.1, 3)

    @pytest.mark.parametrize("x", (3, -1))
    def test_a_library_wye_either_way(self, x):
        self._create_type()
        legs = [(-turn(0), 0.1, 0.05), (turn(0), 0.2, 0.05), (turn(45), 0.2, 0.05)]
        wye_type = self._library_type("Wye", legs)
        self._prefer(self.type, wye_type)
        (host,) = self._draw((-4, 0, 3), (4, 0, 3))
        wye, _, _ = self._branch(host, (1, 0, 3), (x, 2, 3))
        assert ifcopenshell.util.element.get_type(wye) == wye_type
        assert self._assert_connected(wye) == 3
        assert self._axis(host)[1] == ((0.9, 0, 3) if x == 3 else (0.8, 0, 3))

    def test_a_tee_of_another_angle_is_generated(self):
        self._create_type()
        legs = [(-turn(0), 0.12, 0.05), (turn(0), 0.12, 0.05), (turn(90), 0.1, 0.05)]
        tee_type = self._library_type("Tee", legs)
        self._prefer(self.type, tee_type)
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        wye, _, _ = self._branch(host, (1, 0, 3), (3, 2, 3))
        assert ifcopenshell.util.element.get_type(wye) != tee_type
        assert self._assert_connected(wye) == 3


class TestReducers(Library):
    def _reduce(self, *fittings_to_small):
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        tool.Model.get_model_props().mep_inherit_from_port = False
        (segment,) = self._finish(self._start(main, (2, 0, 3), self.small), (4, 0, 3))
        return main, segment, self._fitting(main, segment)

    @pytest.mark.parametrize("is_reversed", (True, False))
    def test_a_library_reducer(self, is_reversed):
        self._create_type()
        self.small = self._segment_type("DN40", 0.02)
        legs = [(-turn(0), 0.05, 0.05), (turn(0), 0.1, 0.02)]
        reducer_type = self._library_type("Reducer", legs[::-1] if is_reversed else legs)
        self._prefer(self.type, (reducer_type, None, self.small))
        main, segment, reducer = self._reduce()
        assert ifcopenshell.util.element.get_type(reducer) == reducer_type
        assert self._assert_connected(reducer) == 2
        assert self._axis(main) == [(0, 0, 3), (2, 0, 3)]
        assert self._axis(segment) == [(2.15, 0, 3), (4, 0, 3)]
        obj = tool.Ifc.get_object(reducer)
        large = [v for v in obj.data.vertices if (obj.matrix_world @ v.co).x < 2.01]
        assert max(abs((obj.matrix_world @ v.co).y) for v in large) > 0.045

    def test_a_generated_transition(self):
        self._create_type()
        self.small = self._segment_type("DN40", 0.02)
        _, _, transition = self._reduce()
        assert ifcopenshell.util.element.get_predefined_type(transition) == "TRANSITION"
        assert self._assert_connected(transition) == 2


class TestActiveSystem(Library):
    def test_new_segments_and_fittings_join_it(self):
        self._create_type()
        system = self._system()
        self._prefer(system, self._elbow())
        tool.System.set_active_system(system)
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3))
        assert not self._fitting(a, b)
        assert not ifcopenshell.util.system.get_element_systems(a)
        tool.Model.get_model_props().mep_use_active_system = True
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3))
        for element in (a, b, self._fitting(a, b)):
            assert ifcopenshell.util.system.get_element_systems(element) == [system]

    def test_it_limits_the_segment_types(self):
        self._create_type()
        self.type.Name = "DN100"
        small, medium = self._segment_type("DN40", 0.02), self._segment_type("DN50", 0.025)
        props = tool.Model.get_model_props()
        props.ifc_class = "IfcPipeSegmentType"
        props.relating_type_id = str(self.type.id())
        system = self._system()
        self._prefer(system, segment_types=[medium, small])
        tool.System.set_active_system(system)
        assert props.relating_type_id == str(self.type.id())
        props.mep_use_active_system = True
        assert props.relating_type_id == str(medium.id())
        names = [item[1] for item in get_enum_items(props, "relating_type_id", bpy.context)]
        assert sorted(names) == ["DN40", "DN50"]
        props.mep_use_active_system = False
        assert len(get_enum_items(props, "relating_type_id", bpy.context)) == 3

    @pytest.mark.parametrize("is_specific_tool", (True, False))
    def test_the_type_is_kept_or_replaced_when_the_available_types_change(self, is_specific_tool):
        self._create_type()
        # Listed before the pipes, so that the class is at another index for the pipe tool.
        self.file.create_entity("IfcDuctSegmentType", ifcopenshell.guid.new(), Name="Duct")
        self.type.Name = "DN100"
        small, medium = self._segment_type("DN40", 0.02), self._segment_type("DN50", 0.025)
        AuthoringData.load("IfcPipeSegmentType" if is_specific_tool else None)
        props = tool.Model.get_model_props()
        props.ifc_class = "IfcPipeSegmentType"
        system = self._system()
        self._prefer(system, segment_types=[medium])
        tool.System.set_active_system(system)
        for element_type, expected in ((small, medium), (medium, medium), (self.type, medium)):
            props.relating_type_id = str(element_type.id())
            props.mep_use_active_system = True
            assert props.relating_type_id == str(expected.id())
            props.mep_use_active_system = False
            assert props.relating_type_id == str(expected.id())
        assert AuthoringData.data["ifc_element_type"] == ("IfcPipeSegmentType" if is_specific_tool else None)

    def test_starting_from_a_type_that_is_hidden(self):
        self._create_type()
        small = self._segment_type("DN40", 0.02)
        (main,) = self._draw((0, 0, 3), (2, 0, 3))
        props = tool.Model.get_model_props()
        props.ifc_class = "IfcPipeSegmentType"
        system = self._system()
        self._prefer(system, segment_types=[small])
        tool.System.set_active_system(system)
        props.mep_use_active_system = True
        assert self._start(main, (2, 0, 3), small).relating_type == self.type


class TestRestrictAngle(Library):
    def _restrict(self, operator, *points, mouse):
        polyline = tool.Model.get_polyline_props().insertion_polyline[0]
        for co in points:
            point = polyline.polyline_points.add()
            point.x, point.y, point.z = co
        if not tool.Model.get_polyline_props().snap_mouse_point:
            tool.Model.get_polyline_props().snap_mouse_point.add()
        mouse_point = tool.Model.get_polyline_props().snap_mouse_point[0]
        mouse_point.x, mouse_point.y, mouse_point.z = mouse
        operator.snapping_points = [{"type": "Plane"}]
        operator.restrict_angle(bpy.context)
        co = Vector((mouse_point.x, mouse_point.y, mouse_point.z)) - operator.get_polyline_points()[-1]
        return [round(c, 3) + 0.0 for c in co.normalized()]

    @pytest.mark.parametrize("mouse, angle", ((10, 0), (30, 45), (60, 45), (170, 45), (-60, -45)))
    def test_the_closest_turn(self, mouse, angle):
        self._create_type()
        self._prefer(self.type, angles=[45])
        result = self._restrict(self._operator(), (0, 0, 3), (2, 0, 3), mouse=Vector((2, 0, 3)) + turn(mouse))
        assert result == [round(c, 3) + 0.0 for c in turn(angle)]

    def test_it_can_be_turned_off(self):
        self._create_type()
        self._prefer(self.type, angles=[45])
        tool.Model.get_model_props().mep_restrict_angles = False
        result = self._restrict(self._operator(), (0, 0, 3), (2, 0, 3), mouse=Vector((2, 0, 3)) + turn(20))
        assert result == [round(c, 3) for c in turn(20)]

    def test_the_first_segment_is_free(self):
        self._create_type()
        self._prefer(self.type, angles=[45])
        result = self._restrict(self._operator(), (0, 0, 3), mouse=Vector((0, 0, 3)) + turn(20))
        assert result == [round(c, 3) for c in turn(20)]

    @pytest.mark.parametrize("mouse, angle", ((10, 45), (120, 135)))
    def test_branches_go_either_way(self, mouse, angle):
        self._create_type()
        self._prefer(self.type, angles=[45])
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        operator = self._start_branch(host, (1, 0, 3))
        result = self._restrict(operator, mouse=Vector((1, 0, 3)) + turn(mouse))
        assert result == [round(c, 3) + 0.0 for c in turn(angle)]

    def test_the_slope_is_kept(self):
        self._create_type()
        self._prefer(self.type, angles=[45])
        operator = self._operator()
        operator.tool_state.slope = -0.02
        x, y, z = self._restrict(operator, (0, 0, 3), (2, 0, 2.96), mouse=(4, 1.8, 2.96))
        assert x == pytest.approx(y, abs=0.002)
        assert z == pytest.approx(-0.02, abs=0.001)

    def test_a_turn_that_is_not_allowed_is_reported(self):
        self._create_type()
        self._prefer(self.type, angles=[45])
        operator = self._operator()
        polyline = tool.Model.get_polyline_props().insertion_polyline[0]
        for co in ((0, 0, 3), (2, 0, 3), (4, 2, 3)):
            point = polyline.polyline_points.add()
            point.x, point.y, point.z = co
        operator.report_angle()
        assert not operator.reports
        polyline.polyline_points[2].y = 0.5
        operator.report_angle()
        assert "14.0 degrees" in operator.reports[0]


class TestEditing(Library):
    def test_the_form(self):
        self._create_type()
        elbow = self._elbow()
        system = self._system()
        bpy.ops.bim.enable_editing_routing_preferences(element=system.id())
        props = tool.System.get_routing_props()
        props.angles = "90, 45°"
        props.has_bend_radius = True
        props.bend_radius = 0.1
        bpy.ops.bim.add_routing_item(collection="segment_types")
        for _ in range(2):
            bpy.ops.bim.add_routing_item(collection="fittings")
        bpy.ops.bim.remove_routing_item(collection="fittings", index=0)
        props.fittings[0].fitting_type = str(elbow.id())
        props.fittings[0].segment_type = str(self.type.id())
        bpy.ops.bim.edit_routing_preferences()
        assert props.element_id == 0
        data = tool.System.get_routing_preferences(system)
        assert data["angles"] == [45, 90]
        assert data["segment_types"] == [self.type]
        assert data["fittings"] == [{"fitting_type": elbow, "segment_type": self.type, "other_segment_type": None}]

        bpy.ops.bim.enable_editing_routing_preferences(element=system.id())
        assert props.angles == "45, 90"
        assert props.has_bend_radius
        assert props.fittings[0].fitting_type == str(elbow.id())
        assert props.fittings[0].other_segment_type == "0"
        # Nothing is left of what was edited before.
        bpy.ops.bim.enable_editing_routing_preferences(element=self.type.id())
        assert not props.angles and not props.fittings and not props.segment_types and not props.has_bend_radius

    def test_invalid_angles(self):
        self._create_type()
        assert parse_angles("45; 22.5,") == [22.5, 45]
        with pytest.raises(ValueError):
            parse_angles("45, 180")
        bpy.ops.bim.enable_editing_routing_preferences(element=self.type.id())
        tool.System.get_routing_props().angles = "right"
        with pytest.raises(RuntimeError):
            bpy.ops.bim.edit_routing_preferences()
        assert tool.System.get_routing_preferences(self.type) is None

    def test_the_panel_data(self):
        self._create_type()
        self._elbow()
        unusable = self.file.create_entity("IfcPipeFittingType", ifcopenshell.guid.new(), PredefinedType="BEND")
        (segment,) = self._draw((0, 0, 3), (2, 0, 3))
        self._prefer(self.type, angles=[45, 90])
        tool.System.set_active_system(self._system())
        tool.Blender.select_and_activate_single_object(bpy.context, tool.Ifc.get_object(segment))
        RoutingData.load()
        assert [(e["is_system"], e["summary"]) for e in RoutingData.data["elements"]] == [
            (False, "45°, 90°"),
            (True, "No preferences"),
        ]
        assert RoutingData.data["unusable_fitting_types"] == {str(unusable.id())}

    def test_the_panel_data_is_updated_with_the_active_system(self):
        self._create_type()
        system = self._system()
        RoutingData.load()
        assert not RoutingData.data["elements"]
        bpy.ops.bim.select_system_products(system=system.id())
        assert not RoutingData.is_loaded

    @pytest.mark.parametrize("is_system", (True, False))
    def test_drawing_the_form(self, is_system):
        self._create_type()
        elbow = self._elbow()
        (segment,) = self._draw((0, 0, 3), (2, 0, 3))
        system = self._system()
        tool.System.set_active_system(system)
        tool.Blender.select_and_activate_single_object(bpy.context, tool.Ifc.get_object(segment))
        element = system if is_system else self.type
        self._prefer(element, elbow, segment_types=[self.type], bend_radius=0.1, bend_length=0.01)
        bpy.ops.bim.enable_editing_routing_preferences(element=element.id())
        panel = MagicMock()
        for name in ("draw_editable_ui", "draw_list_header", "draw_remove"):
            setattr(panel, name, MethodType(getattr(BIM_PT_routing_preferences, name), panel))
        BIM_PT_routing_preferences.draw(panel, bpy.context)
        drawn = {call.args[1] for call in panel.layout.box().row().prop.call_args_list}
        assert {"fitting_type", "other_segment_type", "bend_radius"} <= drawn
        assert ("segment_type" in drawn) == is_system
