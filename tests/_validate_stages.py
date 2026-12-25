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
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, UsdSkel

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


def strip_stage() -> tuple[Usd.Stage, UsdGeom.Mesh]:
    """Three quads in a row (8 points) carrying one primvar of every interpolation, plus a face subset.

    Faces: 0 = (0,1,5,4), 1 = (1,2,6,5), 2 = (2,3,7,6). Primvars:
    ``faceId`` uniform ints [10, 11, 12]; ``st`` faceVarying, indexed (4 values, 12 indices);
    ``ptId`` vertex ints 0..7; skin ``primvars:skel:jointIndices``/``jointWeights`` vertex, elementSize 2.
    Subset ``mid`` holds faces [1, 2].
    """
    stage = Usd.Stage.CreateInMemory('strip.usda')
    mesh = UsdGeom.Mesh.Define(stage, '/Strip')
    mesh.CreatePointsAttr([Gf.Vec3f(x, y, 0) for y in (0, 1) for x in range(4)])
    mesh.CreateFaceVertexCountsAttr([4, 4, 4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 5, 4, 1, 2, 6, 5, 2, 3, 7, 6])
    mesh.CreateExtentAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(3, 1, 0)])
    api = UsdGeom.PrimvarsAPI(mesh)
    api.CreatePrimvar('faceId', Sdf.ValueTypeNames.IntArray, UsdGeom.Tokens.uniform).Set([10, 11, 12])
    st = api.CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.faceVarying)
    st.Set([Gf.Vec2f(*uv) for uv in QUAD_UVS])
    st.SetIndices([0, 1, 2, 3] * 3)
    api.CreatePrimvar('ptId', Sdf.ValueTypeNames.IntArray, UsdGeom.Tokens.vertex).Set(list(range(8)))
    api.CreatePrimvar('skel:jointIndices', Sdf.ValueTypeNames.IntArray, UsdGeom.Tokens.vertex, 2).Set(
        [v for i in range(8) for v in (i % 3, (i + 1) % 3)])
    api.CreatePrimvar('skel:jointWeights', Sdf.ValueTypeNames.FloatArray, UsdGeom.Tokens.vertex, 2).Set(
        [v for i in range(8) for v in (0.75, 0.25)])
    UsdGeom.Subset.CreateGeomSubset(mesh, 'mid', UsdGeom.Tokens.face, [1, 2])
    return stage, mesh


def run_repair(stage: Usd.Stage, check_id: str, profile: str = 'unreal') -> int:
    """Run one check on ``stage`` and apply its repair to the issues it found; return the count fixed."""
    # pylint: disable=import-outside-toplevel
    from deda.core.validate import CheckContext, get_profile, select_checks
    [check] = select_checks([check_id])
    ctx = CheckContext(stage, get_profile(profile))
    issues = check.check(ctx)
    return check.repair(ctx, issues) if issues else 0


def two_triangle_stage(seam: bool) -> tuple[Usd.Stage, UsdGeom.Mesh]:
    """Two triangles of a unit square, split along the diagonal with the diagonal points duplicated.

    Points 0..2 form triangle A, 3..5 triangle B; points 1/3 and 2/4 coincide. The vertex-interpolated
    ``st`` either differs across the diagonal (``seam=True``, a real UV seam) or matches (redundant points).
    """
    stage = Usd.Stage.CreateInMemory('tris.usda')
    mesh = UsdGeom.Mesh.Define(stage, '/Tris')
    mesh.CreatePointsAttr([Gf.Vec3f(*p) for p in [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 0, 0), (0, 1, 0),
                                                   (1, 1, 0)]])
    mesh.CreateFaceVertexCountsAttr([3, 3])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3, 5, 4])
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    mesh.CreateNormalsAttr([Gf.Vec3f(0, 0, 1)] * 6)
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
    uvs = [(0, 0), (1, 0), (0, 1), (1, 0), (0, 1), (1, 1)]
    if seam:
        uvs[3:5] = [(0.5, 0), (0, 0.5)]
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex).Set(
        [Gf.Vec2f(*uv) for uv in uvs])
    return stage, mesh


PNG_1X1 = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
                        '0000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082')


def textured_stage(path, texture: str = 'tex.png', write_texture: bool = True) -> Usd.Stage:
    """The clean cube saved at ``path`` with a UsdUVTexture reading ``texture`` (relative to the file)."""
    stage = Usd.Stage.CreateNew(str(path))
    source = clean_mesh_stage()  # keep the stage alive while its layer is copied
    stage.GetRootLayer().TransferContent(source.GetRootLayer())
    tex = UsdShade.Shader.Define(stage, '/Asset/Mtl/M/Tex')
    tex.CreateIdAttr('UsdUVTexture')
    tex.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(texture))
    surface = UsdShade.Shader(stage.GetPrimAtPath('/Asset/Mtl/M/Surface'))
    surface.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).ConnectToSource(
        tex.CreateOutput('rgb', Sdf.ValueTypeNames.Float3))
    if write_texture:
        (path.parent / texture).write_bytes(PNG_1X1)
    stage.Save()
    return stage


def skinned_stage(element_size: int = 2) -> tuple[Usd.Stage, UsdGeom.Mesh]:
    """A cube skinned to a 3-joint skeleton under a SkelRoot, weights normalised.

    With ``element_size`` n, every vertex gets joints ``(0, 1, 2, 0, ...)`` and weights that sum to 1
    (the first weight largest, then halving).
    """
    stage = Usd.Stage.CreateInMemory('skin.usda')
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    root = UsdSkel.Root.Define(stage, '/Asset')
    stage.SetDefaultPrim(root.GetPrim())
    skel = UsdSkel.Skeleton.Define(stage, '/Asset/Skel')
    skel.CreateJointsAttr(['root', 'root/a', 'root/a/b'])
    skel.CreateBindTransformsAttr([Gf.Matrix4d(1)] * 3)
    skel.CreateRestTransformsAttr([Gf.Matrix4d(1)] * 3)
    mesh = UsdGeom.Mesh.Define(stage, '/Asset/Cube')
    set_cube(mesh)
    binding = UsdSkel.BindingAPI.Apply(mesh.GetPrim())
    binding.CreateSkeletonRel().SetTargets([skel.GetPath()])
    raw = [2.0 ** -k for k in range(element_size)]
    weights = [w / sum(raw) for w in raw]
    binding.CreateJointIndicesPrimvar(False, element_size).Set([k % 3 for _ in range(8) for k in range(element_size)])
    binding.CreateJointWeightsPrimvar(False, element_size).Set(weights * 8)
    binding.CreateGeomBindTransformAttr(Gf.Matrix4d(1))
    return stage, mesh


def blend_shape_stage() -> tuple[Usd.Stage, UsdGeom.Mesh]:
    """``two_triangle_stage(seam=False)`` (redundant points 1/3 and 2/4) with a blend shape whose offsets differ
    on the coincident points, so welding them would break the shape."""
    stage, mesh = two_triangle_stage(seam=False)
    binding = UsdSkel.BindingAPI.Apply(mesh.GetPrim())
    shape = UsdSkel.BlendShape.Define(stage, '/Tris/Open')
    shape.CreateOffsetsAttr([Gf.Vec3f(0, 0, k) for k in range(6)])
    binding.CreateBlendShapesAttr(['Open'])
    binding.CreateBlendShapeTargetsRel().SetTargets([shape.GetPath()])
    return stage, mesh
