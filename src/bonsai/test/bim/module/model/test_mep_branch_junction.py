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
import ifcopenshell.api.root
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.system
import ifcopenshell.validate
import pytest
from mathutils import Matrix, Vector

import bonsai.tool as tool
from test.bim.module.model.test_mep_start_from_port import CLICK, Operator, RunFromPort

pytestmark = pytest.mark.model


class Branch(RunFromPort):
    def _start_branch(self, host, co, relating_type=None):
        tool.Model.get_polyline_props().insertion_polyline.clear()
        operator = Operator(relating_type or self.type)
        obj = tool.Ifc.get_object(host)
        assert operator.can_branch_off(obj)
        snap = SimpleNamespace(segment=host, obj=obj, point=Vector(co))
        operator.hover_branch(bpy.context, snap)
        operator.handle_inserting_polyline(bpy.context, CLICK)
        return operator

    def _branch(self, host, *points, operator=None):
        """Returns the junction, the other half of the host and the segments of the branch."""
        operator = operator or self._start_branch(host, points[0])
        existing = set(self.file.by_type("IfcFlowSegment"))
        existing_fittings = set(self.file.by_type("IfcFlowFitting"))
        segments = self._finish(operator, *points[1:])
        far = [e for e in segments if e.Name == host.Name and self._is_collinear(host, e)]
        fittings = [e for e in tool.System.neighbours_at_ports(host) if e.is_a("IfcFlowFitting")]
        junction = next((e for e in fittings if e not in existing_fittings), None)
        assert len(existing) + len(segments) == len(self.file.by_type("IfcFlowSegment"))
        return junction, (far[0] if far else None), [e for e in segments if e not in far]

    def _is_collinear(self, a, b):
        start, end = tool.Model.get_flow_segment_axis(tool.Ifc.get_object(a))
        direction = (end - start).normalized()
        return all(
            (co - start).cross(direction).length < 1e-3
            for co in tool.Model.get_flow_segment_axis(tool.Ifc.get_object(b))
        )

    def _validate(self):
        logger = ifcopenshell.validate.json_logger()
        ifcopenshell.validate.validate(self.file, logger, express_rules=True)
        assert not [s for s in logger.statements if "Fitting" in str(s) or "Port" in str(s)]


class TestTee(Branch):
    def test_the_host_is_split_and_all_three_ports_are_connected(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        tee, far, (branch,) = self._branch(host, (1, 0, 3), (1, 2, 3))
        assert tee.is_a("IfcPipeFitting")
        assert ifcopenshell.util.element.get_predefined_type(tee) == "JUNCTION"
        assert ifcopenshell.util.element.get_type(tee).Name == "Tee"
        assert self._assert_connected(tee) == 3
        assert set(tool.System.neighbours_at_ports(tee)) == {host, far, branch}
        assert self._axis(host) == [(0, 0, 3), (0.925, 0, 3)]
        assert self._axis(far) == [(1.075, 0, 3), (4, 0, 3)]
        assert self._axis(branch) == [(1, 0.075, 3), (1, 2, 3)]
        self._validate()

    def test_the_body_reaches_the_ports(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        tee, _, _ = self._branch(host, (1, 0, 3), (1, 2, 3))
        obj = tool.Ifc.get_object(tee)
        verts = [obj.matrix_world @ v.co for v in obj.data.vertices]
        assert min(v.x for v in verts) == pytest.approx(0.925, abs=1e-3)
        assert max(v.x for v in verts) == pytest.approx(1.075, abs=1e-3)
        assert min(v.y for v in verts) == pytest.approx(-0.05, abs=2e-3)
        assert max(v.y for v in verts) == pytest.approx(0.075, abs=1e-3)

    def test_the_rest_of_the_run_stays_connected(self):
        self._create_type()
        first, second = self._draw((0, 0, 3), (4, 0, 3), (4, 4, 3))
        bend = self._bend(first, second)
        tee, far, _ = self._branch(first, (1, 0, 3), (1, 2, 3))
        assert set(tool.System.neighbours_at_ports(bend)) == {far, second}
        assert self._assert_connected(tee, bend) == 5

    @pytest.mark.parametrize("is_far_end", (True, False))
    def test_a_mitred_corner_of_the_host_stays_mitred(self, is_far_end):
        self._create_type()
        if is_far_end:
            host, other = self._draw((0, 0, 3), (4, 0, 3), (4, 4, 3))
        else:
            other, host = self._draw((4, 4, 3), (4, 0, 3), (0, 0, 3))
        end = self._axis(host)[1 if is_far_end else 0]
        tee, far, _ = self._branch(host, (1, 0, 3), (1, 2, 3))
        corner = far if is_far_end else host
        rels = [*corner.ConnectedTo, *corner.ConnectedFrom]
        assert [(rel.Description, {rel.RelatingElement, rel.RelatedElement}) for rel in rels] == [
            ("MITRE", {corner, other})
        ]
        assert len([*other.ConnectedTo, *other.ConnectedFrom]) == 1
        assert self._axis(corner)[1 if is_far_end else 0] == end
        assert other in tool.System.neighbours_at_ports(corner)
        assert self._assert_connected(tee) == 3
        obj = tool.Ifc.get_object(corner)
        verts = [obj.matrix_world @ v.co for v in obj.data.vertices]
        assert max(v.x for v in verts) == pytest.approx(4.05, abs=2e-3)
        assert max(v.x + v.y for v in verts) == pytest.approx(4, abs=1e-3)

    def test_a_branch_with_several_segments_off_a_riser(self):
        self._create_type()
        (host,) = self._draw((0, 0, 0), (0, 0, 3))
        tee, far, (first, second) = self._branch(host, (0, 0, 1), (2, 0, 1.02), (2, 2, 1.04))
        assert set(tool.System.neighbours_at_ports(tee)) == {host, far, first}
        assert second in tool.System.neighbours_at_ports(first)
        assert self._assert_connected(tee) == 3

    def test_rectangular_ducts_on_either_side(self):
        self._create_type(is_round=False)
        (host,) = self._draw((0, 0, 3), (6, 0, 3))
        tee, far, (branch,) = self._branch(host, (2, 0, 3), (2, 2, 3))
        assert tee.is_a("IfcDuctFitting")
        assert self._assert_connected(tee) == 3
        other_tee, _, _ = self._branch(far, (4, 0, 3), (4, -2, 3))
        assert self._assert_connected(other_tee) == 3
        assert other_tee != tee

    def test_a_smaller_branch(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        small_type = ifcopenshell.util.element.copy_deep(self.file, self.type)
        material = ifcopenshell.util.element.copy_deep(self.file, ifcopenshell.util.element.get_material(self.type))
        profile = self.file.create_entity("IfcCircleProfileDef", ProfileType="AREA", Radius=0.02)
        material.MaterialProfiles[0].Profile = profile
        ifcopenshell.api.material.unassign_material(self.file, products=[small_type])
        ifcopenshell.api.material.assign_material(
            self.file, products=[small_type], type="IfcMaterialProfileSet", material=material
        )
        obj = bpy.data.objects.new("Small", None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(small_type, obj)
        tool.Model.get_model_props().mep_inherit_from_port = False
        tee, _, (branch,) = self._branch(
            host, None, (1, 2, 3), operator=self._start_branch(host, (1, 0, 3), small_type)
        )
        assert ifcopenshell.util.element.get_type(branch) == small_type
        assert self._assert_connected(tee) == 3
        assert self._axis(host)[1] == (0.955, 0, 3)
        assert self._axis(branch)[0] == (1, 0.06, 3)

    def test_types_are_reused(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (10, 0, 3))
        first, far, _ = self._branch(host, (1, 0, 3), (1, 2, 3))
        second, far, _ = self._branch(far, (3, 0, 3), (3, -2, 3))
        third, _, _ = self._branch(far, (5, 0, 3), (5, 0, 5))
        assert first != second != third
        assert len({ifcopenshell.util.element.get_type(e) for e in (first, second, third)}) == 1
        assert self._assert_connected(first, second, third) == 9


class TestWye(Branch):
    @pytest.mark.parametrize("x", (3, -1))
    def test_both_ways(self, x):
        self._create_type()
        (host,) = self._draw((-4, 0, 3), (4, 0, 3))
        wye, far, (branch,) = self._branch(host, (1, 0, 3), (x, 2, 3))
        assert ifcopenshell.util.element.get_type(wye).Name == "Wye"
        assert self._assert_connected(wye) == 3
        assert set(tool.System.neighbours_at_ports(wye)) == {host, far, branch}

    def test_one_type_is_turned_around(self):
        self._create_type()
        (host,) = self._draw((-4, 0, 3), (4, 0, 3))
        first, far, _ = self._branch(host, (-1, 0, 3), (1, 2, 3))
        second, _, _ = self._branch(far, (2, 0, 3), (0, -2, 3))
        assert ifcopenshell.util.element.get_type(first) == ifcopenshell.util.element.get_type(second)
        assert self._assert_connected(first, second) == 6

    def test_a_rectangular_duct_that_is_turned_around(self):
        self._create_type(is_round=False)
        (host,) = self._draw((-4, 0, 3), (4, 0, 3))
        wye, _, _ = self._branch(host, (1, 0, 3), (-1, 2, 3))
        assert self._assert_connected(wye) == 3

    def test_a_sloped_collector(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (10, 0, 2.8))
        wye, _, _ = self._branch(host, (5, 0, 2.9), (3, 2, 2.957))
        assert self._assert_connected(wye) == 3


class TestTooLittleRoom(Branch):
    @pytest.mark.parametrize(
        "start, end",
        (
            ((0.05, 0, 3), (0.05, 2, 3)),
            ((3.95, 0, 3), (3.95, 2, 3)),
            ((1, 0, 3), (1, 0.05, 3)),
            ((1, 0, 3), (3, 0.1, 3)),
        ),
    )
    def test_the_host_is_left_as_it_was(self, start, end):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        operator = self._start_branch(host, start)
        (segment,) = self._finish(operator, end)
        assert self._axis(host) == [(0, 0, 3), (4, 0, 3)]
        assert not tool.System.neighbours_at_ports(host)
        assert not self.file.by_type("IfcFlowFitting")
        assert self._axis(segment) == [start, end]
        assert len(operator.reports) == 1


class TestSystemAndFlow(Branch):
    def _host(self, system_type=None, flow=None):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (6, 0, 3))
        if system_type:
            self.system = ifcopenshell.api.system.add_system(self.file, ifc_class="IfcDistributionSystem")
            self.system.PredefinedType = system_type
            ifcopenshell.api.system.assign_system(self.file, products=[host], system=self.system)
        if flow:
            self._port(host, (6, 0, 3)).FlowDirection = flow
        return host

    def test_all_new_elements_are_in_the_system(self):
        host = self._host("SEWAGE")
        wye, far, segments = self._branch(host, (3, 0, 3), (2, 1, 3), (2, 3, 3))
        assert len(segments) == 2
        for element in (host, wye, far, *segments):
            assert ifcopenshell.util.system.get_element_systems(element) == [self.system]

    def _flow(self, element, co):
        return self._port(element, co).FlowDirection

    def test_the_host_keeps_flowing(self):
        host = self._host(flow="SOURCE")
        tee, far, (branch,) = self._branch(host, (3, 0, 3), (3, 2, 3))
        assert self._flow(host, self._axis(host)[1]) == "SOURCE"
        assert self._flow(tee, self._axis(host)[1]) == "SINK"
        assert self._flow(tee, self._axis(far)[0]) == "SOURCE"
        assert self._flow(far, self._axis(far)[0]) == "SINK"
        assert self._flow(far, (6, 0, 3)) == "SOURCE"
        # Nothing tells whether a tee collects or distributes.
        assert self._flow(branch, (3, 2, 3)) == "NOTDEFINED"

    @pytest.mark.parametrize("system_type, flow", (("SEWAGE", "SINK"), ("DOMESTICCOLDWATER", "SOURCE")))
    def test_a_tee_flows_like_its_system(self, system_type, flow):
        host = self._host(system_type)
        _, _, (branch,) = self._branch(host, (3, 0, 3), (3, 2, 3))
        assert self._flow(branch, (3, 2, 3)) == flow

    @pytest.mark.parametrize("x, flow", ((1, "SINK"), (5, "SOURCE")))
    def test_a_wye_flows_along_with_the_host(self, x, flow):
        host = self._host(flow="SOURCE")
        _, _, (branch,) = self._branch(host, (3, 0, 3), (x, 2, 3))
        assert self._flow(branch, (x, 2, 3)) == flow

    def test_a_wye_against_the_flow_is_reported(self):
        host = self._host("SEWAGE", flow="SOURCE")
        operator = self._start_branch(host, (3, 0, 3))
        _, _, (branch,) = self._branch(host, None, (5, 2, 3), operator=operator)
        assert self._flow(branch, (5, 2, 3)) == "SINK"
        assert any("against the flow" in report for report in operator.reports)


class TestFindBranch(Branch):
    """Look at the XY plane from above, with 100 pixels per metre and the origin in the middle."""

    def _find(self, elements, mouse):
        region = SimpleNamespace(width=1000, height=1000)
        rv3d = SimpleNamespace(
            perspective_matrix=Matrix.Diagonal((0.2, 0.2, -0.01, 1)),
            view_matrix=Matrix.Translation((0, 0, -10)),
            is_perspective=False,
            view_perspective="ORTHO",
        )
        operator = Operator(self.type)
        operator.objs_2d_bbox = [(tool.Ifc.get_object(e), [0, 1000, 0, 1000]) for e in elements]
        return operator.find_branch(SimpleNamespace(region=region, region_data=rv3d), mouse)

    def test_the_point_on_the_axis(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        snap = self._find([host], (600, 505))
        assert snap.segment == host
        assert (snap.point - Vector((1, 0, 3))).length < 1e-3
        assert self._find([host], (600, 530)) is None
        assert self._find([host], (490, 500)) is None

    def test_the_upper_of_two_crossing_segments(self):
        self._create_type()
        (lower,) = self._draw((0, 0, 1), (4, 0, 1))
        (upper,) = self._draw((1, -2, 3), (1, 2, 3))
        assert self._find([lower, upper], (600, 500)).segment == upper

    def test_a_riser_seen_in_plan(self):
        self._create_type()
        (riser,) = self._draw((0, 0, 0), (0, 0, 3))
        assert self._find([riser], (500, 500)) is None

    def test_other_elements_are_ignored(self):
        self._create_type(is_round=False)
        (duct,) = self._draw((0, 0, 3), (4, 0, 3))
        pipe_type = self.file.create_entity("IfcPipeSegmentType", PredefinedType="RIGIDSEGMENT")
        assert not Operator(pipe_type).can_branch_off(tool.Ifc.get_object(duct))

    def test_picking_another_snap_does_not_branch_off(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        tool.Model.get_polyline_props().insertion_polyline.clear()
        operator = Operator(self.type)
        operator.hover_branch(
            bpy.context, SimpleNamespace(segment=host, obj=tool.Ifc.get_object(host), point=Vector((1, 0, 3)))
        )
        operator.snapping_points = tool.Snap.modify_snapping_point_selection(operator.snapping_points)
        operator.handle_inserting_polyline(bpy.context, CLICK)
        assert operator.has_polyline_points()
        assert operator.source_segment is None
