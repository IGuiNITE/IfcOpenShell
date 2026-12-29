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
"""Branch a pipe or duct segment off the middle of another with a tee or wye."""

from __future__ import annotations

import json
from math import cos, degrees, radians, sin
from typing import Any, Literal, Union

import bpy
import ifcopenshell
import ifcopenshell.api.pset
import ifcopenshell.api.system
import ifcopenshell.util.element
import ifcopenshell.util.representation
import ifcopenshell.util.system
import ifcopenshell.util.unit
import numpy as np
from ifcopenshell.util.shape_builder import ShapeBuilder
from mathutils import Matrix, Vector

import bonsai.core.root
import bonsai.tool as tool
from bonsai.bim.module.model.mep import MEPGenerator, split_mep_segment
from bonsai.bim.module.model.profile import DumbProfileJoiner

# Both in SI units.
MIN_SEGMENT_LENGTH = 0.01
LENGTH_TOLERANCE = 5e-4

DIRECTION_TOLERANCE = 1e-3
MIN_BRANCH_ANGLE = radians(15)
# Branches within this angle of a right angle are tees, and otherwise they are wyes.
TEE_ANGLE_TOLERANCE = radians(5)

# Systems where branches run into the main, or where the main feeds the branches.
COLLECTING_SYSTEMS = {"DRAINAGE", "EXHAUST", "RAINWATER", "SEWAGE", "STORMWATER", "WASTEWATER"}
SUPPLY_SYSTEMS = {
    "COMPRESSEDAIR",
    "DOMESTICCOLDWATER",
    "DOMESTICHOTWATER",
    "FIREPROTECTION",
    "GAS",
    "WATERSUPPLY",
}


class JunctionError(Exception):
    pass


class BranchJunction:
    """Splits ``host`` at ``point`` and connects both halves to ``branch``, which has to start there.

    Nothing is changed if a JunctionError is raised."""

    def __init__(self, host: ifcopenshell.entity_instance, point: Vector, branch: ifcopenshell.entity_instance) -> None:
        self.file = tool.Ifc.get()
        self.unit_scale = ifcopenshell.util.unit.calculate_unit_scale(self.file)
        self.host = host
        self.branch = branch
        self.host_obj = tool.Ifc.get_object(host)
        self.branch_obj = tool.Ifc.get_object(branch)
        self.warnings: list[str] = []
        self.calculate(point)

    def calculate(self, point: Vector) -> None:
        self.host_profile = tool.Model.get_flow_segment_profile(self.host)
        self.branch_profile = tool.Model.get_flow_segment_profile(self.branch)
        if not self.host_profile or not self.branch_profile:
            raise JunctionError("The segments need to have a single profile.")
        self.host_type = ifcopenshell.util.element.get_type(self.host)
        self.branch_type = ifcopenshell.util.element.get_type(self.branch)
        if not self.host_type or not self.branch_type:
            raise JunctionError("The segments need to have a type.")

        start, end = tool.Model.get_flow_segment_axis(self.host_obj)
        self.host_direction = (end - start).normalized()
        self.cut = (point - start).dot(self.host_direction)
        self.point = start + self.host_direction * self.cut
        branch_start, branch_end = tool.Model.get_flow_segment_axis(self.branch_obj)
        self.branch_direction = (branch_end - branch_start).normalized()

        angle = self.host_direction.angle(self.branch_direction)
        # The fitting is turned around if needed, so that it always branches off towards its end.
        self.is_reversed = degrees(angle) > 90.01 and self.is_symmetric(self.host_profile)
        self.run_direction = -self.host_direction if self.is_reversed else self.host_direction
        self.angle = self.run_direction.angle(self.branch_direction)
        if not MIN_BRANCH_ANGLE < self.angle < radians(180) - MIN_BRANCH_ANGLE:
            raise JunctionError(f"The branch has to be at least {degrees(MIN_BRANCH_ANGLE):.0f} degrees off the main.")
        self.is_tee = abs(self.angle - radians(90)) < TEE_ANGLE_TOLERANCE

        self.calculate_lengths()
        near, far = self.start_length, self.end_length
        if self.is_reversed:
            near, far = far, near
        self.cut_start, self.cut_end = self.cut - near, self.cut + far
        if self.cut_start < MIN_SEGMENT_LENGTH or self.cut_end > (end - start).length - MIN_SEGMENT_LENGTH:
            raise JunctionError("There is too little room for the fitting before the end of the existing segment.")
        if (branch_end - branch_start).length < self.branch_length + MIN_SEGMENT_LENGTH:
            raise JunctionError(f"The branch has to be longer than {self.branch_length:.3f} m.")

    def calculate_lengths(self) -> None:
        """Lengths of the legs, so that they reach just past where the two profiles intersect."""
        x_axis = (self.branch_direction - self.run_direction * cos(self.angle)).normalized()
        branch_x_axis = (self.run_direction - self.branch_direction * cos(self.angle)).normalized()
        host_size = self.get_half_size(self.host_obj, self.host_profile, x_axis)
        branch_size = self.get_half_size(self.branch_obj, self.branch_profile, branch_x_axis)
        host_offset = host_size * cos(self.angle)
        self.start_length = max((branch_size - host_offset) / sin(self.angle), 0) + host_size / 2
        self.end_length = max((branch_size + host_offset) / sin(self.angle), 0) + host_size / 2
        self.branch_length = (host_size + branch_size * abs(cos(self.angle))) / sin(self.angle) + branch_size / 2

        if self.is_round(self.host_profile):
            # How round segments are rolled is irrelevant, so use the plane of the branch.
            rotation = Matrix((x_axis, self.run_direction.cross(x_axis), self.run_direction)).transposed()
        else:
            rotation = self.host_obj.matrix_world.to_3x3().normalized()
            if self.is_reversed:
                rotation = rotation @ Matrix.Rotation(radians(180), 3, "X")
        self.matrix = Matrix.Translation(self.point) @ rotation.to_4x4()

        to_local = rotation.inverted()
        self.local_branch_direction = to_local @ self.branch_direction
        if self.is_round(self.branch_profile):
            self.local_branch_x_axis = self.local_branch_direction.orthogonal().normalized()
        else:
            self.local_branch_x_axis = to_local @ tool.Cad.get_basis_vector(self.branch_obj, 0)

    @staticmethod
    def is_round(profile: ifcopenshell.entity_instance) -> bool:
        return profile.is_a("IfcCircleProfileDef")

    @classmethod
    def is_symmetric(cls, profile: ifcopenshell.entity_instance) -> bool:
        return cls.is_round(profile) or profile.is_a("IfcRectangleProfileDef")

    def get_half_size(self, obj: bpy.types.Object, profile: ifcopenshell.entity_instance, direction: Vector) -> float:
        """How far a segment extends from its axis in a direction perpendicular to it, in SI units."""
        if self.is_round(profile):
            return profile.Radius * self.unit_scale
        local_direction = obj.matrix_world.to_3x3().inverted() @ direction
        return max(vertex.co.dot(local_direction) for vertex in obj.data.vertices)

    def create(self) -> ifcopenshell.entity_instance:
        host_flow = self.get_host_flow()
        systems = ifcopenshell.util.system.get_element_systems(self.host)
        far_obj = split_mep_segment(self.host_obj, self.cut)
        assert far_obj
        bpy.context.view_layer.update()
        self.far_host = tool.Ifc.get_entity(far_obj)

        start = self.point - self.host_direction * self.cut
        DumbProfileJoiner().join_E(self.host_obj, start + self.host_direction * self.cut_start, "ATEND")
        DumbProfileJoiner().join_E(far_obj, start + self.host_direction * self.cut_end, "ATSTART")
        DumbProfileJoiner().join_E(self.branch_obj, self.point + self.branch_direction * self.branch_length, "ATSTART")
        bpy.context.view_layer.update()

        fitting_type = self.get_compatible_type() or self.create_type()
        # The fitting is added to the container of the selected object.
        tool.Blender.select_and_activate_single_object(bpy.context, self.host_obj)
        bpy.ops.bim.add_occurrence(relating_type_id=fitting_type.id())
        fitting_obj = bpy.context.active_object
        fitting = tool.Ifc.get_entity(fitting_obj)
        fitting_obj.matrix_world = self.matrix
        bpy.context.view_layer.update()
        tool.Model.sync_object_ifc_position(fitting_obj)

        near_port = MEPGenerator.get_segment_data(self.host)["end_port"]
        far_port = MEPGenerator.get_segment_data(self.far_host)["start_port"]
        branch_port = MEPGenerator.get_segment_data(self.branch)["start_port"]
        for port, flow in ((near_port, host_flow), (far_port, self.get_opposite_flow(host_flow))):
            self.connect(fitting, port, flow)
        self.connect(fitting, branch_port, "NOTDEFINED")

        for system in systems:
            ifcopenshell.api.system.assign_system(self.file, products=[self.far_host, fitting], system=system)
        self.branch_flow = self.get_branch_flow(host_flow, systems)
        self.fitting_port = tool.System.get_connected_port(branch_port)
        return fitting

    def connect(self, fitting: ifcopenshell.entity_instance, port: ifcopenshell.entity_instance, flow: str) -> None:
        position = tool.System.get_port_world_position(port)
        fitting_port = min(
            tool.System.get_ports(fitting),
            key=lambda p: (tool.System.get_port_world_position(p) - position).length,
        )
        ifcopenshell.api.system.connect_port(self.file, port1=port, port2=fitting_port, direction=flow)

    # Flow

    @staticmethod
    def get_opposite_flow(flow: str) -> str:
        return {"SOURCE": "SINK", "SINK": "SOURCE"}.get(flow, flow)

    def get_host_flow(self) -> str:
        """The flow direction of the port at the end of the host. SOURCE is from its start to its end."""
        end_port = MEPGenerator.get_segment_data(self.host).get("end_port")
        flow = tool.System.get_port_flow(end_port) if end_port else "NOTDEFINED"
        return flow if flow in {"SOURCE", "SINK"} else "NOTDEFINED"

    def get_branch_flow(
        self, host_flow: str, systems: list[ifcopenshell.entity_instance]
    ) -> Literal["SOURCE", "SINK", "NOTDEFINED"]:
        """The flow direction of the port of the fitting that the branch is connected to."""
        # In IFC2X3 there is no PredefinedType
        system_types = {getattr(system, "PredefinedType", None) for system in systems}
        flow = "NOTDEFINED"
        if system_types & COLLECTING_SYSTEMS:
            flow = "SINK"
        elif system_types & SUPPLY_SYSTEMS:
            flow = "SOURCE"

        if not self.is_tee and host_flow != "NOTDEFINED":
            # Flow leaves or enters a wye without having to turn back on itself.
            is_along_flow = (self.host_direction.dot(self.branch_direction) > 0) == (host_flow == "SOURCE")
            wye_flow = "SOURCE" if is_along_flow else "SINK"
            if flow not in {"NOTDEFINED", wye_flow}:
                self.warnings.append("The wye points against the flow of the system.")
            elif flow == "NOTDEFINED":
                flow = wye_flow
        return flow

    # Fitting type

    def get_type_data(self) -> dict[str, Any]:
        data = {
            "run_type": self.host_type.GlobalId,
            "branch_type": self.branch_type.GlobalId,
            "start_length": self.start_length / self.unit_scale,
            "end_length": self.end_length / self.unit_scale,
            "branch_length": self.branch_length / self.unit_scale,
            "branch_direction": list(self.local_branch_direction),
        }
        if not self.is_round(self.branch_profile):
            data["branch_x_axis"] = list(self.local_branch_x_axis)
        return data

    def get_type_class(self) -> str:
        return self.host_type.is_a().replace("SegmentType", "FittingType")

    def get_compatible_type(self) -> Union[ifcopenshell.entity_instance, None]:
        data = self.get_type_data()
        for fitting_type in self.file.by_type(self.get_type_class()):
            if fitting_type.PredefinedType != "JUNCTION":
                continue
            pset_data = ifcopenshell.util.element.get_pset(fitting_type, "BBIM_Fitting", "Data")
            if pset_data and self.is_same_data(data, json.loads(pset_data)):
                return fitting_type

    def is_same_data(self, data: dict[str, Any], other: dict[str, Any]) -> bool:
        if data.keys() != other.keys():
            return False
        for key, value in data.items():
            if isinstance(value, str):
                if value != other[key]:
                    return False
                continue
            tolerance = LENGTH_TOLERANCE / self.unit_scale if key.endswith("_length") else DIRECTION_TOLERANCE
            if not np.allclose(value, other[key], rtol=0, atol=tolerance):
                return False
        return True

    def create_type(self) -> ifcopenshell.entity_instance:
        name = "Tee" if self.is_tee else "Wye"
        obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        fitting_type = bonsai.core.root.assign_class(
            tool.Ifc,
            tool.Collector,
            tool.Root,
            obj=obj,
            ifc_class=self.get_type_class(),
            predefined_type="JUNCTION",
            should_add_representation=False,
        )
        z_axis = Vector((0, 0, 1))
        builder = ShapeBuilder(self.file)
        run = builder.extrude(
            self.host_profile,
            (self.start_length + self.end_length) / self.unit_scale,
            position=(0, 0, -self.start_length / self.unit_scale),
        )
        branch = builder.extrude(
            self.branch_profile,
            self.branch_length / self.unit_scale,
            position_z_axis=self.local_branch_direction,
            position_x_axis=self.local_branch_x_axis,
        )
        body = ifcopenshell.util.representation.get_context(self.file, "Model", "Body", "MODEL_VIEW")
        # Will implicitly remove the empty mesh.
        tool.Model.replace_object_ifc_representation(body, obj, builder.get_representation(body, [run, branch]))

        pset = ifcopenshell.api.pset.add_pset(self.file, product=fitting_type, name="BBIM_Fitting")
        data = self.file.createIfcText(json.dumps(self.get_type_data()))
        ifcopenshell.api.pset.edit_pset(self.file, pset=pset, properties={"Data": data})

        bpy.context.view_layer.update()
        for direction, length in (
            (-z_axis, self.start_length),
            (z_axis, self.end_length),
            (self.local_branch_direction, self.branch_length),
        ):
            rotation = z_axis.rotation_difference(direction).to_matrix().to_4x4()
            port = ifcopenshell.api.system.add_port(self.file, element=fitting_type)
            port.FlowDirection = "NOTDEFINED"
            if self.file.schema != "IFC2X3":
                port.PredefinedType = tool.System.get_port_predefined_type(self.host)
            tool.Model.edit_element_placement(
                port, obj.matrix_world @ Matrix.Translation(direction * length) @ rotation
            )
        return fitting_type
