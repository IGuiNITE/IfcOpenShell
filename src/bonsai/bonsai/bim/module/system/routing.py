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
"""Edit the routing preferences of segment types and systems."""

from typing import TYPE_CHECKING, Literal, Union

import bpy
import ifcopenshell

import bonsai.tool as tool
from bonsai.bim.module.system.data import RoutingData


def parse_angles(text: str) -> list[float]:
    """Raises a ValueError if an angle is not a number between 0 and 180."""
    angles = {float(value) for value in text.replace("°", "").replace(";", ",").split(",") if value.strip()}
    if not all(0 < angle < 180 for angle in angles):
        raise ValueError("Angles have to be between 0 and 180 degrees.")
    return sorted(angles)


class EnableEditingRoutingPreferences(bpy.types.Operator):
    bl_idname = "bim.enable_editing_routing_preferences"
    bl_label = "Edit Routing Preferences"
    bl_description = "Edit the angles, segment types and fittings that are used when drawing pipes and ducts"
    bl_options = {"REGISTER", "UNDO"}
    element: bpy.props.IntProperty()

    if TYPE_CHECKING:
        element: int

    def execute(self, context):
        RoutingData.is_loaded = False
        props = tool.System.get_routing_props()
        for name in ("has_bend_radius", "bend_radius", "bend_length", "angles", "segment_types", "fittings"):
            props.property_unset(name)
        props.element_id = self.element
        preferences = tool.System.get_routing_preferences(tool.Ifc.get().by_id(self.element))
        if not preferences:
            return {"FINISHED"}
        props.angles = ", ".join(f"{angle:g}" for angle in preferences["angles"])
        if preferences["bend_radius"] is not None:
            props.has_bend_radius = True
            props.bend_radius = preferences["bend_radius"]
            props.bend_length = preferences["bend_length"] or props.bend_length
        for segment_type in preferences["segment_types"]:
            props.segment_types.add().segment_type = str(segment_type.id())
        for row in preferences["fittings"]:
            item = props.fittings.add()
            for key, element_type in row.items():
                if element_type:
                    setattr(item, key, str(element_type.id()))
        return {"FINISHED"}


class DisableEditingRoutingPreferences(bpy.types.Operator):
    bl_idname = "bim.disable_editing_routing_preferences"
    bl_label = "Cancel Editing Routing Preferences"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        tool.System.get_routing_props().element_id = 0
        return {"FINISHED"}


class EditRoutingPreferences(bpy.types.Operator, tool.Ifc.Operator):
    bl_idname = "bim.edit_routing_preferences"
    bl_label = "Save Routing Preferences"
    bl_options = {"REGISTER", "UNDO"}

    def _execute(self, context):
        props = tool.System.get_routing_props()
        try:
            angles = parse_angles(props.angles)
        except ValueError:
            self.report({"ERROR"}, "The angles should be numbers between 0 and 180, such as 45, 90.")
            return {"CANCELLED"}

        def get_type(value: str) -> Union[ifcopenshell.entity_instance, None]:
            return tool.Ifc.get().by_id(int(value)) if int(value) else None

        element = tool.Ifc.get().by_id(props.element_id)
        preferences = {
            "angles": angles,
            "bend_radius": props.bend_radius if props.has_bend_radius else None,
            "bend_length": props.bend_length if props.has_bend_radius else None,
            # Without duplicates, but in order as the first one is the default.
            "segment_types": list(dict.fromkeys(get_type(item.segment_type) for item in props.segment_types)),
            "fittings": [
                {key: get_type(getattr(item, key)) for key in ("fitting_type", "segment_type", "other_segment_type")}
                for item in props.fittings
            ],
        }
        tool.System.set_routing_preferences(element, preferences)
        props.element_id = 0
        tool.Model.update_routing_types()
        return {"FINISHED"}


class AddRoutingItem(bpy.types.Operator):
    bl_idname = "bim.add_routing_item"
    bl_label = "Add"
    bl_options = {"REGISTER", "UNDO"}
    collection: bpy.props.EnumProperty(items=[(i, i, "") for i in ("segment_types", "fittings")])

    if TYPE_CHECKING:
        collection: Literal["segment_types", "fittings"]

    def execute(self, context):
        getattr(tool.System.get_routing_props(), self.collection).add()
        return {"FINISHED"}


class RemoveRoutingItem(bpy.types.Operator):
    bl_idname = "bim.remove_routing_item"
    bl_label = "Remove"
    bl_options = {"REGISTER", "UNDO"}
    collection: bpy.props.EnumProperty(items=[(i, i, "") for i in ("segment_types", "fittings")])
    index: bpy.props.IntProperty()

    if TYPE_CHECKING:
        collection: Literal["segment_types", "fittings"]
        index: int

    def execute(self, context):
        getattr(tool.System.get_routing_props(), self.collection).remove(self.index)
        return {"FINISHED"}
