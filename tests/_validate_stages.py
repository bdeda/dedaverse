# ###################################################################################
#
# Copyright 2025 Ben Deda
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# ###################################################################################
"""Stage builders shared by the deda.core.validate tests (not collected by pytest)."""
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade

CUBE_POINTS = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
               (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
CUBE_FACES = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
CUBE_NORMALS = [(0, 0, -1), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0)]
QUAD_UVS = [(0, 0), (1, 0), (1, 1), (0, 1)]


def clean_mesh_stage() -> Usd.Stage:
    """A small asset that passes every check: a UV'd, normalled, material-bound cube."""
    stage = Usd.Stage.CreateInMemory('clean.usda')
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    root = UsdGeom.Xform.Define(stage, '/Asset')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.Scope.Define(stage, '/Asset/Geo')
    mesh = UsdGeom.Mesh.Define(stage, '/Asset/Geo/Cube')
    set_cube(mesh)
    material = UsdShade.Material.Define(stage, '/Asset/Mtl/M')
    shader = UsdShade.Shader.Define(stage, '/Asset/Mtl/M/Surface')
    shader.CreateIdAttr('UsdPreviewSurface')
    material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    return stage


def set_cube(mesh: UsdGeom.Mesh) -> None:
    """Author a closed unit cube with faceVarying st and normals on ``mesh``."""
    mesh.CreatePointsAttr([Gf.Vec3f(*p) for p in CUBE_POINTS])
    mesh.CreateFaceVertexCountsAttr([4] * len(CUBE_FACES))
    mesh.CreateFaceVertexIndicesAttr([i for face in CUBE_FACES for i in face])
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    mesh.CreateExtentAttr([Gf.Vec3f(-1, -1, -1), Gf.Vec3f(1, 1, 1)])
    mesh.CreateNormalsAttr([Gf.Vec3f(*n) for n in CUBE_NORMALS for _ in range(4)])
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.faceVarying)
    st = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray,
                                                 UsdGeom.Tokens.faceVarying)
    st.Set([Gf.Vec2f(*uv) for _ in CUBE_FACES for uv in QUAD_UVS])


def instanced_stage(count: int = 3) -> Usd.Stage:
    """``count`` instanceable references to one class prim holding the clean cube."""
    stage = clean_mesh_stage()
    proto = stage.CreateClassPrim('/Proto')
    set_cube(UsdGeom.Mesh.Define(stage, '/Proto/Cube'))
    for i in range(count):
        prim = stage.DefinePrim(f'/Asset/Inst{i}', 'Xform')
        prim.GetReferences().AddInternalReference(proto.GetPath())
        prim.SetInstanceable(True)
    return stage
