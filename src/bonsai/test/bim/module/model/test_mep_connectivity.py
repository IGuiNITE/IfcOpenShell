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

from unittest.mock import MagicMock

import bpy
import ifcopenshell.api.system
import ifcopenshell.util.element
import pytest
from mathutils import Vector

import bonsai.tool as tool
from bonsai.bim.handler import redo_post, undo_post
from bonsai.bim.module.model.mep_connectivity import PortGapDecorator, get_port_gaps, is_mitred
from bonsai.bim.module.model.workspace import Hotkey
from test.bim.module.model.test_mep_routing import Library

pytestmark = pytest.mark.model


class Connected(Library):
    def _move(self, element, offset, **kwargs):
        """Move an element like a user would, and then regenerate."""
        obj = tool.Ifc.get_object(element)
        obj.location += Vector(offset)
        bpy.context.view_layer.update()
        tool.Blender.select_and_activate_single_object(bpy.context, obj)
        return bpy.ops.bim.regenerate_distribution_element(**kwargs)

    def _all(self):
        return [e for e in self.file.by_type("IfcDistributionElement") if tool.Ifc.get_object(e)]

    def _assert_in_contact(self):
        """Also after the placements have been read back from the IFC."""
        assert not get_port_gaps(self._all())
        assert not PortGapDecorator.is_installed
        for element in self._all():
            assert not tool.Ifc.is_moved(tool.Ifc.get_object(element))

    def _location(self, element):
        return tuple(round(co, 3) + 0.0 for co in tool.Ifc.get_object(element).location)

    def _equipment(self, location, port, ifc_class="IfcSanitaryTerminal"):
        bpy.ops.mesh.primitive_cube_add(size=0.2, location=location)
        obj = bpy.context.active_object
        bpy.ops.bim.assign_class(ifc_class=ifc_class, predefined_type="NOTDEFINED", userdefined_type="")
        element = tool.Ifc.get_entity(obj)
        bpy.context.scene.cursor.location = port
        tool.System.create_port_at_cursor(element)
        return element

    def _tee(self):
        self._create_type()
        (host,) = self._draw((0, 0, 3), (4, 0, 3))
        return (host, *self._branch(host, (2, 0, 3), (2, 3, 3)))


class TestTee(Connected):
    def test_moving_the_main_towards_the_branch(self):
        host, tee, far, (branch,) = self._tee()
        self._move(host, (0, 0.5, 0))
        assert self._axis(branch) == [(2, 0.575, 3), (2, 3, 3)]
        assert self._axis(far) == [(2.075, 0.5, 3), (4, 0.5, 3)]
        assert self._assert_connected(tee) == 3
        self._assert_in_contact()

    def test_moving_the_branch_along_the_main(self):
        host, tee, far, (branch,) = self._tee()
        self._move(branch, (0.5, 0, 0))
        assert self._axis(host) == [(0, 0, 3), (2.425, 0, 3)]
        assert self._axis(far) == [(2.575, 0, 3), (4, 0, 3)]
        assert self._assert_connected(tee) == 3
        self._assert_in_contact()

    def test_moving_the_tee(self):
        host, tee, far, (branch,) = self._tee()
        self._move(tee, (-0.5, -0.25, 0))
        assert self._axis(host) == [(0, -0.25, 3), (1.425, -0.25, 3)]
        assert self._axis(branch) == [(1.5, -0.175, 3), (1.5, 3, 3)]
        self._assert_in_contact()

    def test_resizing_a_segment(self):
        host, tee, far, (branch,) = self._tee()
        tool.Blender.select_and_activate_single_object(bpy.context, tool.Ifc.get_object(host))
        bpy.ops.bim.enable_editing_pipe_segment()
        tool.Model.get_pipe_segment_props(tool.Ifc.get_object(host)).length = 1.5
        bpy.ops.bim.finish_editing_pipe_segment()
        assert self._location(tee) == (1.575, 0, 3)
        assert self._axis(far) == [(1.65, 0, 3), (4, 0, 3)]
        assert self._axis(branch) == [(1.575, 0.075, 3), (1.575, 3, 3)]
        self._assert_in_contact()

    def test_a_wye(self):
        self._create_type()
        (host,) = self._draw((-4, 0, 3), (4, 0, 3))
        wye, far, (branch,) = self._branch(host, (0, 0, 3), (2, 2, 3))
        self._move(host, (0, 0.5, 0))
        assert self._assert_connected(wye) == 3
        self._assert_in_contact()

    def test_regenerating_without_a_change(self):
        host, tee, far, (branch,) = self._tee()
        before = [self._axis(e) for e in (host, far, branch)]
        self._move(host, (0, 0, 0))
        assert [self._axis(e) for e in (host, far, branch)] == before
        self._assert_in_contact()


class TestRuns(Connected):
    def _run(self, *points):
        self._create_type()
        self._prefer(self.type, self._elbow(90))
        return self._draw_run(*points)

    def test_library_elbows_follow(self):
        a, b, c = self._run((0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 2, 3))
        self._move(b, (0.5, 0, 0))
        assert self._axis(a) == [(0, 0, 3), (2.42, 0, 3)]
        assert self._axis(c) == [(2.58, 2, 3), (4, 2, 3)]
        self._assert_in_contact()

    def test_segments_on_the_way_are_moved(self):
        a, b, c = self._run((0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 2, 3))
        self._move(a, (0, 0, 0.5))
        assert self._axis(b) == [(2, 0.08, 3.5), (2, 1.92, 3.5)]
        assert self._axis(c) == [(2.08, 2, 3.5), (4, 2, 3.5)]
        self._assert_in_contact()

    def test_mitred_segments(self):
        self._create_type()
        a, b, c = self._draw((0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 2, 3))
        assert is_mitred(a, b)
        self._move(b, (0.5, 0, 0.25))
        (_, start), (end, last) = self._axis(a), self._axis(c)
        assert start[1:] == (0, 3.25) and start[0] == pytest.approx(2.5, abs=0.06)
        assert end[1:] == (2, 3.25) and end[0] == pytest.approx(2.5, abs=0.06)
        assert last == (4, 2, 3.25)
        self._assert_in_contact()

    def test_a_mitred_corner_next_to_a_tee(self):
        self._create_type()
        first, second = self._draw((0, 0, 3), (4, 0, 3), (4, 4, 3))
        tee, far, branch = self._branch(first, (1, 0, 3), (1, -2, 3))
        self._assert_in_contact()
        self._move(second, (0.5, 0.784, 0))
        self._assert_in_contact()
        assert is_mitred(far, second)
        assert self._location(tee) == (1, 0, 3)
        assert self._axis(first) == [(0, 0, 3), (0.925, 0, 3)]
        # The outer edge of the corner, as mitred segments are measured before they are cut.
        assert self._axis(far) == [(1.075, 0, 3), (4.55, 0, 3)]

    def test_several_moved_elements(self):
        a, b, c, d = self._run((0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 2, 3), (4, 4, 3))
        for element in (b, self._fitting(b, c), c):
            obj = tool.Ifc.get_object(element)
            obj.location.y += 0.5
        bpy.context.view_layer.update()
        objs = [tool.Ifc.get_object(e) for e in (b, self._fitting(b, c), c)]
        tool.Blender.set_objects_selection(bpy.context, objs[0], objs)
        bpy.ops.bim.regenerate_distribution_element()
        assert self._axis(a) == [(0, 0.5, 3), (1.92, 0.5, 3)]
        assert self._axis(c) == [(2.08, 2.5, 3), (3.92, 2.5, 3)]
        assert self._axis(d) == [(4, 2.58, 3), (4, 4, 3)]
        self._assert_in_contact()

    def test_a_segment_that_cannot_absorb_it_is_moved(self):
        a, b, c = self._run((0, 0, 3), (2, 0, 3), (2, 0.5, 3), (4, 0.5, 3))
        self._move(a, (0, 1, 0))
        assert self._axis(b) == [(2, 1.08, 3), (2, 1.42, 3)]
        assert self._axis(c) == [(2.08, 1.5, 3), (4, 1.5, 3)]
        self._assert_in_contact()

    def test_generated_bends_and_transitions(self):
        self._create_type()
        small = self._segment_type("DN40", 0.02)
        self._prefer(self.type, bend_radius=0.05, bend_length=0.02)
        a, b = self._draw_run((0, 0, 3), (2, 0, 3), (2, 2, 3))
        tool.Model.get_model_props().mep_inherit_from_port = False
        (c,) = self._finish(self._start(b, (2, 2, 3), small), (2, 4, 3))
        assert len(self.file.by_type("IfcPipeFitting")) == 2
        for element in self._all():
            tool.Model.sync_object_ifc_position(tool.Ifc.get_object(element))
        self._move(a, (0, 0.2, 0))
        self._assert_in_contact()
        self._move(c, (0.2, 0, 0.1))
        self._assert_in_contact()


class TestEquipment(Connected):
    def _fixture(self, *points):
        """A fixture at the first point, and a run from there."""
        self._create_type()
        self._prefer(self.type, self._elbow(90))
        start = Vector(points[0])
        fixture = self._equipment(start + Vector((0, 0, 0.1)), start)
        return fixture, self._finish(self._start(fixture, start), *points[1:])

    def test_moving_a_fixture(self):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        self._move(fixture, (0.5, 0, 0.25))
        assert self._axis(drop) == [(0.5, 0, 3.25), (0.5, 0, 2.08)]
        assert self._axis(run) == [(0.58, 0, 2), (3, 0, 2)]
        self._assert_in_contact()

    def test_a_segment_is_turned_a_little_to_reach_a_fixture(self):
        fixture, (segment,) = self._fixture((0, 0, 3), (3, 0, 3))
        other = self._equipment((3.1, 0, 3), (3, 0, 3))
        ifcopenshell.api.system.connect_port(
            self.file, port1=self._port(segment, (3, 0, 3)), port2=self._port(other, (3, 0, 3))
        )
        self._move(fixture, (0, 0.05, 0))
        assert self._axis(segment) == [(0, 0.05, 3), (3, 0, 3)]
        assert self._location(other) == (3.1, 0, 3)
        self._assert_in_contact()

    def test_a_network_that_cannot_follow_is_left_as_it_was(self):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        before = [self._axis(e) for e in (drop, run)]
        elbow = self._fitting(drop, run)
        location = self._location(elbow)
        self._move(run, (0, 1, 0))
        assert self._location(fixture) == (0, 0, 3.1)
        assert self._axis(drop) == before[0]
        assert self._location(elbow) == location
        assert PortGapDecorator.is_installed
        assert PortGapDecorator.gaps[0].port == tool.System.get_ports(fixture)[0]

        # The marks are gone once it is resolved.
        self._move(run, (0, -1, 0))
        assert [self._axis(e) for e in (drop, run)] == before
        self._assert_in_contact()

    def test_equipment_is_moved_if_asked_to(self):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        self._move(run, (0, 1, 0), move_equipment=True)
        assert self._location(fixture) == (0, 1, 3.1)
        self._assert_in_contact()

    @pytest.mark.parametrize("move_equipment", (True, False))
    def test_the_hotkey(self, move_equipment):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        obj = tool.Ifc.get_object(run)
        obj.location.y += 1
        bpy.context.view_layer.update()
        tool.Blender.select_and_activate_single_object(bpy.context, obj)
        bpy.ops.bim.hotkey(hotkey="S_G", move_equipment=move_equipment)
        assert self._location(fixture) == (0, 1 if move_equipment else 0, 3.1)
        assert PortGapDecorator.is_installed != move_equipment

    def test_the_hotkey_shows_the_warning_and_the_option(self):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        obj = tool.Ifc.get_object(run)
        obj.location.y += 1
        bpy.context.view_layer.update()
        tool.Blender.select_and_activate_single_object(bpy.context, obj)
        hotkey = MagicMock(hotkey="S_G", move_equipment=False, active_material_usage="PROFILE")
        hotkey.is_distribution_element = Hotkey.is_distribution_element
        Hotkey.hotkey_S_G(hotkey)
        (level, message), _ = hotkey.report.call_args
        assert level == {"WARNING"}
        assert "left as they are" in message
        Hotkey.draw(hotkey, bpy.context)
        hotkey.layout.row().prop.assert_called_once_with(hotkey, "move_equipment")

    @pytest.mark.parametrize("handler", (undo_post, redo_post))
    def test_the_marks_are_gone_after_undoing(self, handler):
        fixture, (drop, run) = self._fixture((0, 0, 3), (0, 0, 2), (3, 0, 2))
        self._move(run, (0, 1, 0))
        assert PortGapDecorator.is_installed
        handler(bpy.context.scene)
        assert not PortGapDecorator.is_installed

    def test_a_valve_moves_along_with_the_run(self):
        self._create_type()
        valve = self._equipment((2.1, 0, 3), (2, 0, 3), "IfcValve")
        bpy.context.scene.cursor.location = (2.2, 0, 3)
        tool.System.create_port_at_cursor(valve)
        (a,) = self._finish(self._start(valve, (2, 0, 3)), (0, 0, 3))
        (b,) = self._finish(self._start(valve, (2.2, 0, 3)), (4, 0, 3))
        self._move(a, (0, 1, 0))
        assert self._location(valve) == (2.1, 1, 3)
        assert self._axis(b) == [(2.2, 1, 3), (4, 1, 3)]
        self._assert_in_contact()


class TestLoop(Connected):
    def _loop(self):
        self._create_type()
        self._prefer(self.type, self._elbow(90))
        a, b, c = self._draw_run((0, 0, 3), (4, 0, 3), (4, 4, 3), (0, 4, 3))
        (d,) = self._finish(self._start(c, (0, 4, 3)), (0, 0.0, 3))
        elbow_type = ifcopenshell.util.element.get_type(self._fitting(a, b))
        assert elbow_type
        from bonsai.bim.module.model.mep_routing import RoutingPreferences, add_elbow

        add_elbow(d, a, RoutingPreferences([self.type]))
        return a, b, c, d

    def test_a_side_can_be_moved(self):
        a, b, c, d = self._loop()
        self._move(b, (1, 0, 0))
        assert self._axis(a) == [(0.08, 0, 3), (4.92, 0, 3)]
        assert self._location(d) in {(0, 0.08, 3), (0, 3.92, 3)}
        self._assert_in_contact()

    def test_all_of_it_can_be_raised(self):
        a, b, c, d = self._loop()
        self._move(b, (0, 0, 1))
        assert {co[2] for e in (a, b, c, d) for co in self._axis(e)} == {4}
        self._assert_in_contact()


class TestValidate(Connected):
    def test_ports_that_are_apart(self):
        a, b, c = TestRuns._run(self, (0, 0, 3), (2, 0, 3), (2, 2, 3), (4, 2, 3))
        bpy.ops.bim.validate_mep_connections()
        assert not PortGapDecorator.is_installed
        tool.Ifc.get_object(b).location.z += 0.1
        bpy.context.view_layer.update()
        bpy.ops.bim.validate_mep_connections()
        assert len(PortGapDecorator.gaps) == 2
        selected = {tool.Ifc.get_entity(obj) for obj in bpy.context.selected_objects}
        assert selected == {b, self._fitting(a, b), self._fitting(b, c)}
        PortGapDecorator.uninstall()

    def test_mitred_segments_are_in_contact_where_their_axes_meet(self):
        self._create_type()
        _, b = self._draw((0, 0, 3), (2, 0, 3), (2, 2, 3))
        assert not get_port_gaps(self._all())
        tool.Ifc.get_object(b).location.z += 0.1
        bpy.context.view_layer.update()
        assert len(get_port_gaps(self._all())) == 1
