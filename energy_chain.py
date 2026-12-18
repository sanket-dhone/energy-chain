# SPDX-License-Identifier: GPL-2.0-or-later
"""Energy Chain - a cable carrier (drag chain) that folds like the real thing.

Select the fixed end, then the moving end (active), and press Create Energy
Chain (Sidebar (N) > Cable). The chain runs straight out of the fixed end,
turns through a 180 degree loop and runs back to the moving end. Its length
never changes: when the moving end travels, the loop rolls along at half the
speed, exactly like an e-chain on a machine axis.

It is built with Geometry Nodes on the chain's path, so it follows the end
objects live, in animation playback and in renders, with no scripts running.
Links are generated (two alternating link types, like real chains) or taken
from your own link object.

End pieces (mounting brackets) can be hooked onto both ends: pick your part
under End Pieces, then tell the add-on once where its pin bore is (select the
bore rim in Edit Mode > Set Hook from Selection). The part then sits on the
first and the last pin, turned like the link next to it, and moves with them.
"""

bl_info = {
    "name": "Energy Chain",
    "author": "Sanket Dhone",
    "version": (1, 1, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > Cable, or right-click menu with two objects selected",
    "description": "Cable carrier / drag chain between a fixed and a moving object: "
                   "constant length, rolling 180 degree loop, live with animation",
    "category": "Add Mesh",
}

import math

import bmesh
import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty)
from bpy.types import Operator, Panel, PropertyGroup
from mathutils import Matrix, Vector

CHAIN_GROUP = "Energy Chain Path"
CHAIN_MODIFIER = "Energy Chain"
CHAIN_VERSION = 2  # 2: end pieces
LINKS_COLLECTION = "Energy Chain Links"
MATERIAL_NAME = "Energy Chain"
MATERIAL_COLOR = (0.55, 0.15, 0.60, 1.0)  # the purple of common plastic e-chains

AXIS_ITEMS = (
    ('PX', "+X", "Run out of the fixed end along its +X axis"),
    ('NX', "-X", "Run out of the fixed end along its -X axis"),
    ('PY', "+Y", "Run out of the fixed end along its +Y axis"),
    ('NY', "-Y", "Run out of the fixed end along its -Y axis"),
    ('PZ', "+Z", "Run out of the fixed end along its +Z axis"),
    ('NZ', "-Z", "Run out of the fixed end along its -Z axis"),
)
AXES = {'PX': (1, 0, 0), 'NX': (-1, 0, 0), 'PY': (0, 1, 0),
        'NY': (0, -1, 0), 'PZ': (0, 0, 1), 'NZ': (0, 0, -1)}
PART_AXIS_ITEMS = tuple((key, label, "The part's own %s axis" % label) for key, label, _desc in AXIS_ITEMS)

# An end piece's hook frame: X points into the chain, Y along the pin, Z outside the bend.
TURN = Matrix.Rotation(math.pi, 3, 'Z')  # at the moving end the part faces the other way
FLIP = Matrix.Rotation(math.pi, 3, 'X')  # mount on the inside of the bend instead

LENGTH_DESC = ("Chain length in millimetres, rounded to whole links. It never "
               "changes; the loop rolls instead")
AXIS_DESC = ("Direction the chain leaves the fixed end in, as one of the fixed "
             "end's own axes. The loop forms that way and the moving end travels along it")

_building = False


class ChainError(Exception):
    """The chain can't be built as asked. Nothing has been changed yet."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def mm_to_units(scene, mm):
    """Blender units for a length in millimetres, honouring the unit scale."""
    metres = mm * 0.001
    units = scene.unit_settings
    if units.system != 'NONE':
        metres /= units.scale_length
    return metres


def units_to_mm(scene, value):
    return value / mm_to_units(scene, 1.0)


def socket(sockets, key):
    """A node socket by name or identifier, preferring enabled ones."""
    found = [s for s in sockets if s.identifier == key or s.name == key]
    for item in found:
        if item.enabled:
            return item
    if found:
        return found[0]
    raise KeyError(key)


def _modifier_input(mod, identifier):
    """(owner, key) of a Geometry Nodes modifier input: Blender 5 keeps them
    under modifier.properties.inputs, 4.x as modifier ID properties."""
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        return props.inputs[identifier], "value"
    return mod, identifier


def set_input(mod, name, value):
    ids = group_inputs(mod.node_group)
    owner, key = _modifier_input(mod, ids[name])
    owner[key] = value


def get_input(mod, name):
    ids = group_inputs(mod.node_group)
    owner, key = _modifier_input(mod, ids[name])
    return owner[key]


def group_inputs(group):
    return {item.name: item.identifier for item in group.interface.items_tree
            if item.item_type == 'SOCKET' and item.in_out == 'INPUT'}


def chain_of(obj):
    """The chain `obj` is, else None."""
    if obj is not None and obj.energy_chain.is_chain:
        return obj
    return None


def selection_ends(context):
    """(fixed, moving) of a two-object selection: the active object moves."""
    objects = context.selected_objects
    active = context.active_object
    moving = active if active in objects else objects[-1]
    fixed = objects[1] if objects[0] == moving else objects[0]
    return fixed, moving


def unscaled(matrix):
    """`matrix` without its scale (rotation and translation only)."""
    loc, rot, _scale = matrix.decompose()
    return Matrix.Translation(loc) @ rot.to_matrix().to_4x4()


def layout_numbers(chain, scene):
    """Where the chain stands, in millimetres: (travel of the moving end along
    the axis, loop radius, allowed travel either way, link count)."""
    s = chain.energy_chain
    moving = s.moving_end
    if moving is None or chain.parent is None:
        return None
    frame = chain.matrix_world.inverted()
    start = Vector(s.start_offset) * mm_to_units(scene, 1.0)
    end = frame @ (unscaled(moving.matrix_world) @ (Vector(s.end_offset) * mm_to_units(scene, 1.0)))
    axis = Vector(AXES[s.travel_axis])
    span = end - start
    travel = span.dot(axis)
    radius = (span - axis * travel).length / 2.0
    pitch = mm_to_units(scene, s.pitch)
    links = max(2, round(mm_to_units(scene, s.length) / pitch))
    reach = links * pitch - math.pi * radius
    return (units_to_mm(scene, travel), units_to_mm(scene, radius),
            units_to_mm(scene, reach), links)


# ---------------------------------------------------------------------------
# links
# ---------------------------------------------------------------------------
def chain_material():
    mat = bpy.data.materials.get(MATERIAL_NAME)
    if mat is None:
        mat = bpy.data.materials.new(MATERIAL_NAME)
        mat.diffuse_color = MATERIAL_COLOR
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = MATERIAL_COLOR
            bsdf.inputs["Roughness"].default_value = 0.45
    return mat


def _stadium(bm, x0, x1, z_half, radius, y0, y1, segments=8):
    """Solid plate in the XZ plane between y0 and y1: a rectangle from x0 to x1
    and -z_half..z_half with corners rounded by `radius`."""
    radius = min(radius, z_half, (x1 - x0) / 2.0)
    outline = []
    for cx, cz, start in ((x1 - radius, z_half - radius, 0.0), (x0 + radius, z_half - radius, 90.0),
                          (x0 + radius, -z_half + radius, 180.0), (x1 - radius, -z_half + radius, 270.0)):
        for k in range(segments + 1):
            a = math.radians(start + 90.0 * k / segments)
            outline.append((cx + radius * math.cos(a), cz + radius * math.sin(a)))
    near = [bm.verts.new((x, y0, z)) for x, z in outline]
    far = [bm.verts.new((x, y1, z)) for x, z in outline]
    bm.faces.new(near[::-1])
    bm.faces.new(far)
    count = len(outline)
    for i in range(count):
        j = (i + 1) % count
        bm.faces.new((near[i], near[j], far[j], far[i]))


def _box(bm, lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    v = [bm.verts.new(co) for co in ((x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                                     (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))]
    for f in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        bm.faces.new([v[i] for i in f])


def _pin(bm, x, y_face, z, radius, depth, outward, segments=12):
    ring_a, ring_b = [], []
    for k in range(segments):
        a = 2.0 * math.pi * k / segments
        px, pz = x + radius * math.cos(a), z + radius * math.sin(a)
        ring_a.append(bm.verts.new((px, y_face, pz)))
        ring_b.append(bm.verts.new((px, y_face + outward * depth, pz)))
    bm.faces.new(ring_a[::-1] if outward > 0 else ring_a)
    bm.faces.new(ring_b if outward > 0 else ring_b[::-1])
    for k in range(segments):
        j = (k + 1) % segments
        quad = (ring_a[k], ring_a[j], ring_b[j], ring_b[k])
        bm.faces.new(quad if outward > 0 else quad[::-1])


def build_link_mesh(mesh, pitch, width, height, plate, outer):
    """One chain link from its rear pin (origin) to its front pin (+X at `pitch`).
    +Y is across the chain, +Z the outside of the loop. Outer links carry their
    plates outermost, inner links just inside them, so neighbours overlap at the
    pins without touching - like the plates of a real chain."""
    bm = bmesh.new()
    reach = 0.45 * pitch  # how far a plate runs past its pins
    half_w = width / 2.0
    y_outer = half_w if outer else half_w - plate
    for side in (1.0, -1.0):
        y0, y1 = side * (y_outer - plate), side * y_outer
        _stadium(bm, -reach, pitch + reach, height / 2.0, min(height / 2.0, reach), min(y0, y1), max(y0, y1))
    inner_face = half_w - 2.0 * plate
    bar = 0.18 * height
    for z0, z1 in ((height / 2.0 - bar, height / 2.0), (-height / 2.0, -height / 2.0 + bar)):
        _box(bm, (0.3 * pitch, -inner_face, z0), (0.7 * pitch, inner_face, z1))
    if outer:
        for x in (0.0, pitch):
            for side in (1.0, -1.0):
                _pin(bm, x, side * half_w, 0.0, 0.16 * height, 0.35 * plate, side)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    for poly in mesh.polygons:
        poly.use_smooth = False


def links_collection(scene):
    coll = bpy.data.collections.get(LINKS_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(LINKS_COLLECTION)
        coll.hide_viewport = True
        coll.hide_render = True
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    return coll


def ensure_links(chain, scene):
    """The chain's own generated outer and inner link objects, (re)built to its
    current size. Returns (outer, inner)."""
    s = chain.energy_chain
    size = [mm_to_units(scene, v) for v in (s.pitch, s.width, s.height, s.plate)]
    coll = links_collection(scene)
    mat = s.material or chain_material()
    result = []
    for kind, pointer in (("Outer", "outer_link"), ("Inner", "inner_link")):
        obj = getattr(s, pointer)
        if obj is None:
            mesh = bpy.data.meshes.new("%s Link %s" % (chain.name, kind))
            obj = bpy.data.objects.new(mesh.name, mesh)
            coll.objects.link(obj)
            obj.energy_chain.is_link_template = True
            setattr(s, pointer, obj)
        build_link_mesh(obj.data, *size, outer=(kind == "Outer"))
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        result.append(obj)
    return tuple(result)


# ---------------------------------------------------------------------------
# chain path (Geometry Nodes)
# ---------------------------------------------------------------------------
def chain_group():
    """Shared node group: lay pins along straight run - 180 degree loop - straight
    run with a fixed total length, then place alternating links pin to pin and
    the end pieces on the first and last pin. Returns (group, rebuilt)."""
    group = bpy.data.node_groups.get(CHAIN_GROUP)
    if group is not None and group.get("energy_chain_version") == CHAIN_VERSION:
        return group, False
    if group is None:
        group = bpy.data.node_groups.new(CHAIN_GROUP, 'GeometryNodeTree')
    group.nodes.clear()
    group.interface.clear()
    face = group.interface
    face.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    for name, kind in (("Moving End", 'NodeSocketObject'), ("Length", 'NodeSocketFloat'),
                       ("Pitch", 'NodeSocketFloat'), ("Travel Axis", 'NodeSocketVector'),
                       ("Start Offset", 'NodeSocketVector'), ("End Offset", 'NodeSocketVector'),
                       ("Outer Link", 'NodeSocketObject'), ("Inner Link", 'NodeSocketObject')):
        face.new_socket(name, in_out='INPUT', socket_type=kind)
    for prefix in ("Fixed Piece", "Moving Piece"):
        face.new_socket(prefix, in_out='INPUT', socket_type='NodeSocketObject')
        for suffix in ("Location", "Rotation", "Scale"):
            item = face.new_socket("%s %s" % (prefix, suffix), in_out='INPUT', socket_type='NodeSocketVector')
            if suffix == "Scale":
                item.default_value = (1.0, 1.0, 1.0)
    face.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')

    nodes, links = group.nodes, group.links
    ins = nodes.new("NodeGroupInput")
    outs = nodes.new("NodeGroupOutput")

    def node(idname, **props):
        n = nodes.new(idname)
        for key, value in props.items():
            setattr(n, key, value)
        return n

    def link(a, b):
        links.new(a, b)

    def out_of(n, key=None):
        return n.outputs[0] if key is None else socket(n.outputs, key)

    def into(n, key):
        return n.inputs[key] if isinstance(key, int) else socket(n.inputs, key)

    def math_op(op, a, b=None):
        n = node("ShaderNodeMath", operation=op)
        for idx, val in ((0, a), (1, b)):
            if val is None:
                continue
            if isinstance(val, (int, float)):
                n.inputs[idx].default_value = val
            else:
                link(val, n.inputs[idx])
        return n.outputs[0]

    def vec_op(op, a, b=None):
        n = node("ShaderNodeVectorMath", operation=op)
        vin = [s for s in n.inputs if s.enabled]
        for idx, val in enumerate((a, b)):
            if val is None:
                continue
            if op == 'SCALE' and idx == 1:
                target = socket(n.inputs, "Scale")
            else:
                target = vin[idx]
            if isinstance(val, (int, float)):
                target.default_value = val
            else:
                link(val, target)
        key = "Value" if op in ('DOT_PRODUCT', 'LENGTH', 'DISTANCE') else "Vector"
        return socket(n.outputs, key)

    # the moving end, in the chain's (= fixed end's) space
    end_info = node("GeometryNodeObjectInfo", transform_space='RELATIVE')
    link(out_of(ins, "Moving End"), into(end_info, "Object"))
    rotate = node("FunctionNodeRotateVector")
    link(out_of(ins, "End Offset"), into(rotate, "Vector"))
    link(out_of(end_info, "Rotation"), into(rotate, "Rotation"))
    end_point = vec_op('ADD', out_of(end_info, "Location"), out_of(rotate))
    start = out_of(ins, "Start Offset")
    axis = vec_op('NORMALIZE', out_of(ins, "Travel Axis"))
    span = vec_op('SUBTRACT', end_point, start)
    travel = vec_op('DOT_PRODUCT', span, axis)
    across = vec_op('SUBTRACT', span, vec_op('SCALE', axis, travel))
    height = vec_op('LENGTH', across)
    normal = vec_op('NORMALIZE', across)
    radius = math_op('MAXIMUM', math_op('MULTIPLY', height, 0.5), 1e-6)
    pitch = out_of(ins, "Pitch")
    count = math_op('MAXIMUM', math_op('ROUND', math_op('DIVIDE', out_of(ins, "Length"), pitch)), 2.0)
    total = math_op('MULTIPLY', count, pitch)
    loop = math_op('MULTIPLY', radius, math.pi)
    # straight run before the loop: (length - loop + travel) / 2
    run = math_op('MULTIPLY', math_op('ADD', math_op('SUBTRACT', total, loop), travel), 0.5)

    index = node("GeometryNodeInputIndex")
    along = math_op('MULTIPLY', out_of(index), pitch)
    # first run
    p1 = vec_op('ADD', start, vec_op('SCALE', axis, along))
    # loop: angle = (s - run) / radius
    angle = math_op('DIVIDE', math_op('SUBTRACT', along, run), radius)
    forward = math_op('ADD', run, math_op('MULTIPLY', radius, math_op('SINE', angle)))
    lift = math_op('SUBTRACT', radius, math_op('MULTIPLY', radius, math_op('COSINE', angle)))
    p2 = vec_op('ADD', vec_op('ADD', start, vec_op('SCALE', axis, forward)), vec_op('SCALE', normal, lift))
    # return run: forward = 2 run + loop - s, at full height
    back = math_op('SUBTRACT', math_op('ADD', math_op('MULTIPLY', run, 2.0), loop), along)
    p3 = vec_op('ADD', vec_op('ADD', start, vec_op('SCALE', axis, back)), vec_op('SCALE', normal, height))

    in_run = node("FunctionNodeCompare", data_type='FLOAT', operation='LESS_EQUAL')
    link(along, into(in_run, "A"))
    link(run, into(in_run, "B"))
    in_loop = node("FunctionNodeCompare", data_type='FLOAT', operation='LESS_EQUAL')
    link(along, into(in_loop, "A"))
    link(math_op('ADD', run, loop), into(in_loop, "B"))
    after_run = node("GeometryNodeSwitch", input_type='VECTOR')
    link(out_of(in_loop, "Result"), into(after_run, "Switch"))
    link(p3, into(after_run, "False"))
    link(p2, into(after_run, "True"))
    position = node("GeometryNodeSwitch", input_type='VECTOR')
    link(out_of(in_run, "Result"), into(position, "Switch"))
    link(out_of(after_run), into(position, "False"))
    link(p1, into(position, "True"))

    points = node("GeometryNodePoints")
    link(math_op('ADD', count, 1.0), into(points, "Count"))
    link(out_of(position), into(points, "Position"))

    # each link points from its pin to the next one
    here = node("GeometryNodeInputPosition")
    ahead = node("GeometryNodeSampleIndex", data_type='FLOAT_VECTOR', domain='POINT', clamp=True)
    link(out_of(points), into(ahead, "Geometry"))
    link(out_of(here), into(ahead, "Value"))
    link(math_op('ADD', out_of(index), 1.0), into(ahead, "Index"))
    chord = vec_op('NORMALIZE', vec_op('SUBTRACT', out_of(ahead), out_of(here)))
    face_x = node("FunctionNodeAlignRotationToVector", axis='X')
    link(chord, into(face_x, "Vector"))
    width_axis = vec_op('CROSS_PRODUCT', axis, normal)
    face_y = node("FunctionNodeAlignRotationToVector", axis='Y', pivot_axis='X')
    link(out_of(face_x), into(face_y, "Rotation"))
    link(width_axis, into(face_y, "Vector"))

    kinds = node("GeometryNodeGeometryToInstance")
    for name in ("Outer Link", "Inner Link"):
        info = node("GeometryNodeObjectInfo", transform_space='ORIGINAL')
        link(out_of(ins, name), into(info, "Object"))
        link(out_of(info, "Geometry"), into(kinds, "Geometry"))
    real = node("FunctionNodeCompare", data_type='FLOAT', operation='LESS_THAN')
    link(out_of(index), into(real, "A"))
    link(count, into(real, "B"))
    place = node("GeometryNodeInstanceOnPoints")
    link(out_of(points), into(place, "Points"))
    link(out_of(real, "Result"), into(place, "Selection"))
    link(out_of(kinds), into(place, "Instance"))
    into(place, "Pick Instance").default_value = True
    link(math_op('MODULO', out_of(index), 2.0), into(place, "Instance Index"))
    link(out_of(face_y), into(place, "Rotation"))

    # end pieces: moved so their hook sits at the origin (Location/Rotation/Scale,
    # worked out in Python), then put on a pin, turned like the link next to it
    def sample(value, data_type, at):
        n = node("GeometryNodeSampleIndex", data_type=data_type, domain='POINT', clamp=True)
        link(out_of(points), into(n, "Geometry"))
        link(value, into(n, "Value"))
        if isinstance(at, (int, float)):
            into(n, "Index").default_value = int(at)
        else:
            link(at, into(n, "Index"))
        return out_of(n)

    def end_piece(prefix, pin, turned_like):
        info = node("GeometryNodeObjectInfo", transform_space='ORIGINAL')
        link(out_of(ins, prefix), into(info, "Object"))
        into(info, "As Instance").default_value = True
        euler = node("FunctionNodeEulerToRotation")
        link(out_of(ins, prefix + " Rotation"), into(euler, "Euler"))
        hooked = node("GeometryNodeTransform")
        link(out_of(info, "Geometry"), into(hooked, "Geometry"))
        link(out_of(ins, prefix + " Location"), into(hooked, "Translation"))
        link(out_of(euler), into(hooked, "Rotation"))
        link(out_of(ins, prefix + " Scale"), into(hooked, "Scale"))
        placed = node("GeometryNodeTransform")
        link(out_of(hooked), into(placed, "Geometry"))
        link(sample(out_of(here), 'FLOAT_VECTOR', pin), into(placed, "Translation"))
        link(sample(out_of(face_y), 'QUATERNION', turned_like), into(placed, "Rotation"))
        return out_of(placed)

    join = node("GeometryNodeJoinGeometry")
    link(out_of(place), into(join, "Geometry"))
    link(end_piece("Fixed Piece", 0, 0), into(join, "Geometry"))
    # the last pin is the moving end; its rotation comes from the last link
    link(end_piece("Moving Piece", count, math_op('SUBTRACT', count, 1.0)), into(join, "Geometry"))
    link(out_of(join), into(outs, "Geometry"))
    group["energy_chain_version"] = CHAIN_VERSION
    return group, True


def all_chains():
    return [obj for obj in bpy.data.objects
            if obj.energy_chain.is_chain and obj.modifiers.get(CHAIN_MODIFIER) is not None]


def piece_axes(part):
    """The part's hook frame (columns: into the chain, along the pin, outside the
    bend) in the part's own axes, or None if the two chosen axes are parallel."""
    ps = part.energy_chain
    x, y = Vector(AXES[ps.hook_forward]), Vector(AXES[ps.hook_pin])
    if abs(x.dot(y)) > 0.5:
        return None
    return Matrix((x, y, x.cross(y))).transposed()


def piece_transform(part, turn, flip):
    """(location, rotation, scale) moving the part's mesh so its hook sits at the
    origin with the hook frame on the axes: the pin frame then places it."""
    axes = piece_axes(part)
    if axes is None:
        return None
    rot = axes.transposed()  # the part's axes -> hook frame
    if flip:
        rot = FLIP @ rot
    if turn:
        rot = TURN @ rot
    scale = part.matrix_world.to_scale()  # the part keeps the size it has in the scene
    hook = Vector(part.energy_chain.hook)
    location = -(rot @ Vector([s * h for s, h in zip(scale, hook)]))
    return location, Vector(rot.to_euler('XYZ')), scale


def end_pieces(chain):
    """[(part, flip) at the fixed end, (part, flip) at the moving end]; part is
    None where that end has none."""
    s = chain.energy_chain
    fixed = s.end_piece if s.use_piece_fixed else None
    moving = (s.end_piece_moving or s.end_piece) if s.use_piece_moving else None
    return [(fixed, s.flip_piece_fixed), (moving, s.flip_piece_moving)]


def push_inputs(chain, scene):
    """Write the chain's settings into its Geometry Nodes modifier."""
    s = chain.energy_chain
    mod = chain.modifiers.get(CHAIN_MODIFIER)
    if mod is None or mod.node_group is None:
        return
    if s.link_source == 'CUSTOM' and s.custom_link is not None:
        outer = inner = s.custom_link
    else:
        outer, inner = ensure_links(chain, scene)
    unit = mm_to_units(scene, 1.0)
    for name, value in (("Moving End", s.moving_end),
                        ("Length", s.length * unit),
                        ("Pitch", s.pitch * unit),
                        ("Travel Axis", Vector(AXES[s.travel_axis])),
                        ("Start Offset", Vector(s.start_offset) * unit),
                        ("End Offset", Vector(s.end_offset) * unit),
                        ("Outer Link", outer), ("Inner Link", inner)):
        set_input(mod, name, value)
    for (prefix, turn), (part, flip) in zip((("Fixed Piece", False), ("Moving Piece", True)),
                                            end_pieces(chain)):
        placed = piece_transform(part, turn, flip) if part is not None else None
        if placed is None:
            part, placed = None, (Vector(), Vector(), Vector((1.0, 1.0, 1.0)))
        set_input(mod, prefix, part)
        for suffix, value in zip(("Location", "Rotation", "Scale"), placed):
            set_input(mod, "%s %s" % (prefix, suffix), value)
    chain.update_tag()


def apply_chain(chain, scene):
    """Push the chain's settings into its links and its Geometry Nodes modifier."""
    mod = chain.modifiers.get(CHAIN_MODIFIER)
    if mod is None or mod.type != 'NODES':
        mod = chain.modifiers.new(CHAIN_MODIFIER, 'NODES')
    group, rebuilt = chain_group()
    mod.node_group = group
    mod.show_expanded = False
    push_inputs(chain, scene)
    if rebuilt:
        # a rebuilt group has new input slots: refill every other chain that shares it
        for other in all_chains():
            if other != chain:
                push_inputs(other, scene)


def refresh_chains_using(part, scene):
    for chain in all_chains():
        s = chain.energy_chain
        if part in (s.end_piece, s.end_piece_moving):
            apply_chain(chain, scene)


def _update(self, context):
    if self.is_chain and not _building:
        apply_chain(self.id_data, context.scene)


def _hook_update(self, context):
    if not _building:
        refresh_chains_using(self.id_data, context.scene)


def _piece_poll(self, obj):
    return obj.type == 'MESH' and obj != self.id_data and not obj.energy_chain.is_chain


def hook_from_points(points, lo, hi):
    """Hook settings from bore vertices (in the part's own coordinates) and the
    part's bounding box `lo`..`hi`: (hook, toward-chain axis, pin axis).

    The pin axis is the one whose two cross extents of the selection match (a
    bore is round). The hook goes to the bore's centre, moved onto the part's
    middle plane along the pin (brackets are symmetric across the chain), so the
    rim on one side is enough. The part's bulk lies behind the hook, so the axis
    pointing from the bulk to the hook points into the chain."""
    sel_lo = [min(p[i] for p in points) for i in range(3)]
    sel_hi = [max(p[i] for p in points) for i in range(3)]
    ext = [b - a for a, b in zip(sel_lo, sel_hi)]
    pin = min(range(3), key=lambda i: abs(ext[(i + 1) % 3] - ext[(i + 2) % 3]))
    hook = Vector([(a + b) / 2.0 for a, b in zip(sel_lo, sel_hi)])
    middle = Vector([(a + b) / 2.0 for a, b in zip(lo, hi)])
    hook[pin] = middle[pin]
    away = hook - middle
    forward = max((i for i in range(3) if i != pin), key=lambda i: abs(away[i]))
    sign = 'P' if away[forward] >= 0.0 else 'N'
    return hook, sign + "XYZ"[forward], 'P' + "XYZ"[pin]


def fit_length(chain, scene, slack_links=2):
    """Length that just fits the current pose plus `slack_links` of slack on the
    loop side, in mm (so the loop sits a little beyond both ends)."""
    s = chain.energy_chain
    numbers = layout_numbers(chain, scene)
    if numbers is None:
        return s.length
    travel, radius, _reach, _links = numbers
    return abs(travel) + math.pi * radius + 2 * slack_links * s.pitch


# ---------------------------------------------------------------------------
# properties
# ---------------------------------------------------------------------------
class ECHAIN_ObjectProps(PropertyGroup):
    is_chain: BoolProperty(options={'HIDDEN'})
    is_link_template: BoolProperty(options={'HIDDEN'})
    moving_end: PointerProperty(
        name="Moving End", type=bpy.types.Object,
        description="Object the free end of the chain is fixed to", update=_update)
    length: FloatProperty(
        name="Length (mm)", description=LENGTH_DESC, default=1000.0, min=1.0,
        soft_max=20000.0, precision=1, step=100, update=_update)
    pitch: FloatProperty(
        name="Pitch (mm)", description="Distance between two link pins",
        default=40.0, min=1.0, soft_max=500.0, precision=1, step=100, update=_update)
    width: FloatProperty(
        name="Width (mm)", description="Outer width of the chain",
        default=126.0, min=1.0, soft_max=2000.0, precision=1, step=100, update=_update)
    height: FloatProperty(
        name="Height (mm)", description="Outer height of a link",
        default=54.0, min=1.0, soft_max=500.0, precision=1, step=100, update=_update)
    plate: FloatProperty(
        name="Plate (mm)", description="Thickness of a side plate",
        default=4.0, min=0.2, soft_max=50.0, precision=1, step=10, update=_update)
    travel_axis: EnumProperty(
        name="Travel Axis", description=AXIS_DESC, items=AXIS_ITEMS, default='PX', update=_update)
    start_offset: FloatVectorProperty(
        name="Start Offset (mm)", description="Where the chain starts, in the fixed end's space",
        size=3, default=(0.0, 0.0, 0.0), precision=1, update=_update)
    end_offset: FloatVectorProperty(
        name="End Offset (mm)", description="Where the chain ends, in the moving end's space",
        size=3, default=(0.0, 0.0, 0.0), precision=1, update=_update)
    link_source: EnumProperty(
        name="Links", items=(('GENERATED', "Generated", "Build links from the sizes above"),
                             ('CUSTOM', "Custom Object", "Use your own link object: origin at the "
                              "rear pin, +X to the front pin, +Y across, +Z outside")),
        default='GENERATED', update=_update)
    custom_link: PointerProperty(name="Link Object", type=bpy.types.Object, update=_update)
    material: PointerProperty(name="Material", type=bpy.types.Material, update=_update)
    outer_link: PointerProperty(type=bpy.types.Object, options={'HIDDEN'})
    inner_link: PointerProperty(type=bpy.types.Object, options={'HIDDEN'})

    # end pieces (set on a chain)
    end_piece: PointerProperty(
        name="End Piece", type=bpy.types.Object, poll=_piece_poll, update=_update,
        description="Mounting bracket hooked onto the chain's ends. Set its hook once: select its "
                    "pin bore in Edit Mode > Set Hook from Selection")
    end_piece_moving: PointerProperty(
        name="Moving End Part", type=bpy.types.Object, poll=_piece_poll, update=_update,
        description="A different part for the moving end, for example the variant with pins "
                    "instead of bores. Empty: the End Piece at both ends")
    use_piece_fixed: BoolProperty(
        name="Fixed End", default=True, update=_update, description="Put an end piece on the fixed end")
    use_piece_moving: BoolProperty(
        name="Moving End", default=True, update=_update, description="Put an end piece on the moving end")
    flip_piece_fixed: BoolProperty(
        name="Flip", default=False, update=_update,
        description="Turn the part over, so its mounting side faces the inside of the bend")
    flip_piece_moving: BoolProperty(
        name="Flip", default=False, update=_update,
        description="Turn the part over, so its mounting side faces the inside of the bend")

    # hook (set on a part used as an end piece)
    hook_set: BoolProperty(options={'HIDDEN'})
    hook: FloatVectorProperty(
        name="Hook", size=3, subtype='TRANSLATION', unit='LENGTH', precision=4, update=_hook_update,
        description="The point that sits on the chain's end pin (the centre of the pin bore), "
                    "in the part's own coordinates")
    hook_forward: EnumProperty(
        name="Toward Chain", items=PART_AXIS_ITEMS, default='PX', update=_hook_update,
        description="The part's axis that points from the hook into the chain")
    hook_pin: EnumProperty(
        name="Pin Axis", items=PART_AXIS_ITEMS, default='PY', update=_hook_update,
        description="The part's axis along the pin, across the chain")


class ECHAIN_SceneProps(PropertyGroup):
    pitch: FloatProperty(name="Pitch (mm)", default=40.0, min=1.0, soft_max=500.0, precision=1, step=100)
    width: FloatProperty(name="Width (mm)", default=126.0, min=1.0, soft_max=2000.0, precision=1, step=100)
    height: FloatProperty(name="Height (mm)", default=54.0, min=1.0, soft_max=500.0, precision=1, step=100)
    travel_axis: EnumProperty(name="Travel Axis", description=AXIS_DESC, items=AXIS_ITEMS, default='PX')


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------
class ECHAIN_OT_create(Operator):
    bl_idname = "object.energy_chain_create"
    bl_label = "Create Energy Chain"
    bl_description = ("Run an energy chain from the other selected object (fixed end) "
                      "to the active one (moving end)")
    bl_options = {'REGISTER', 'UNDO'}

    pitch: FloatProperty(name="Pitch (mm)", default=40.0, min=1.0, soft_max=500.0, precision=1, step=100)
    width: FloatProperty(name="Width (mm)", default=126.0, min=1.0, soft_max=2000.0, precision=1, step=100)
    height: FloatProperty(name="Height (mm)", default=54.0, min=1.0, soft_max=500.0, precision=1, step=100)
    travel_axis: EnumProperty(name="Travel Axis", description=AXIS_DESC, items=AXIS_ITEMS, default='PX')
    slack: IntProperty(name="Slack (links)", default=2, min=0, max=100,
                       description="Links of slack beyond the current pose on the loop side")

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def invoke(self, context, event):
        defaults = context.scene.energy_chain_defaults
        for name in ("pitch", "width", "height", "travel_axis"):
            if not self.properties.is_property_set(name):
                setattr(self, name, getattr(defaults, name))
        return self.execute(context)

    def execute(self, context):
        global _building
        if len(context.selected_objects) != 2:
            self.report({'ERROR'}, "Select exactly two objects: the fixed end, then the moving end")
            return {'CANCELLED'}
        context.evaluated_depsgraph_get()  # valid matrices, also on redo
        fixed, moving = selection_ends(context)
        scene = context.scene
        frame = unscaled(fixed.matrix_world)
        span = frame.inverted() @ moving.matrix_world.translation
        axis = Vector(AXES[self.travel_axis])
        if (span - axis * span.dot(axis)).length < mm_to_units(scene, 1.0):
            self.report({'ERROR'}, "The moving end sits on the travel axis: nothing to loop "
                        "round. Pick another Travel Axis")
            return {'CANCELLED'}

        mesh = bpy.data.meshes.new("Energy Chain")
        chain = bpy.data.objects.new("Energy Chain", mesh)
        context.collection.objects.link(chain)
        chain.parent = fixed
        # follow the fixed end's position and rotation but not its scale
        scale = fixed.matrix_world.to_scale()
        chain.matrix_parent_inverse = Matrix.Diagonal(
            [1.0 / c if abs(c) > 1e-12 else 1.0 for c in scale] + [1.0])
        _building = True
        try:
            s = chain.energy_chain
            s.is_chain = True
            s.moving_end = moving
            s.pitch, s.width, s.height = self.pitch, self.width, self.height
            s.plate = max(1.0, round(self.width * 0.03, 1))
            s.travel_axis = self.travel_axis
        finally:
            _building = False
        context.view_layer.update()
        s.length = fit_length(chain, scene, self.slack)  # applies everything

        for obj in context.selected_objects:
            obj.select_set(False)
        chain.select_set(True)
        context.view_layer.objects.active = chain
        numbers = layout_numbers(chain, scene)
        self.report({'INFO'}, "Energy chain %s -> %s: %d links, loop radius %.0f mm" % (
            fixed.name, moving.name, numbers[3], numbers[1]))
        return {'FINISHED'}


class ChainOperator:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and chain_of(context.active_object) is not None


class ECHAIN_OT_fit_length(ChainOperator, Operator):
    bl_idname = "object.energy_chain_fit_length"
    bl_label = "Fit Length to Pose"
    bl_description = ("Set the length so the current pose fits with a little slack "
                      "(use this at one end of the travel)")

    slack: IntProperty(name="Slack (links)", default=2, min=0, max=100)

    def execute(self, context):
        chain = chain_of(context.active_object)
        chain.energy_chain.length = fit_length(chain, context.scene, self.slack)
        return {'FINISHED'}


class ECHAIN_OT_delete(ChainOperator, Operator):
    bl_idname = "object.energy_chain_delete"
    bl_label = "Delete Energy Chain"
    bl_description = "Delete this chain and its generated links. The end objects stay"

    def execute(self, context):
        chain = chain_of(context.active_object)
        s = chain.energy_chain
        doomed = [o for o in (s.outer_link, s.inner_link) if o is not None]
        meshes = [o.data for o in doomed] + [chain.data]
        name = chain.name
        bpy.data.batch_remove(ids=doomed + [chain])
        bpy.data.batch_remove(ids=[m for m in meshes if m.users == 0])
        self.report({'INFO'}, "Deleted %s" % name)
        return {'FINISHED'}


class ECHAIN_OT_set_hook(Operator):
    bl_idname = "object.energy_chain_set_hook"
    bl_label = "Set Hook from Selection"
    bl_description = ("Use the selected pin bore (its rim on one or both sides) as the point "
                      "where this part hooks onto the chain's end pin")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.edit_object
        return context.mode == 'EDIT_MESH' and obj is not None and obj.type == 'MESH'

    def execute(self, context):
        global _building
        obj = context.edit_object
        bm = bmesh.from_edit_mesh(obj.data)
        points = [v.co.copy() for v in bm.verts if v.select]
        if len(points) < 3:
            self.report({'ERROR'}, "Select the rim of the pin bore first (Alt+click its edge loop)")
            return {'CANCELLED'}
        lo = [min(v.co[i] for v in bm.verts) for i in range(3)]
        hi = [max(v.co[i] for v in bm.verts) for i in range(3)]
        hook, forward, pin = hook_from_points(points, lo, hi)
        ps = obj.energy_chain
        _building = True
        try:
            ps.hook, ps.hook_forward, ps.hook_pin = hook, forward, pin
            ps.hook_set = True
        finally:
            _building = False
        refresh_chains_using(obj, context.scene)
        mm = [units_to_mm(context.scene, v) for v in hook]
        labels = dict((key, label) for key, label, _desc in PART_AXIS_ITEMS)
        self.report({'INFO'}, "Hook at (%.1f, %.1f, %.1f) mm; %s points to the chain, pin along %s" % (
            mm[0], mm[1], mm[2], labels[forward], labels[pin]))
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
class ECHAIN_PT_base:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Cable"
    bl_context = "objectmode"


class ECHAIN_PT_create(ECHAIN_PT_base, Panel):
    bl_idname = "ECHAIN_PT_create"
    bl_label = "Energy Chain"

    def draw(self, context):
        d = context.scene.energy_chain_defaults
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column(align=True)
        col.prop(d, "pitch")
        col.prop(d, "width")
        col.prop(d, "height")
        layout.prop(d, "travel_axis")
        col = layout.column(align=True)
        pair = len(context.selected_objects) == 2
        if pair:
            fixed, moving = selection_ends(context)
            col.label(text="Fixed: " + fixed.name, icon='PINNED')
            col.label(text="Moving: %s (active)" % moving.name, icon='UNPINNED')
        else:
            col.label(text="Select fixed end, then moving end", icon='INFO')
        row = layout.row()
        row.scale_y = 1.4
        row.enabled = pair
        row.operator(ECHAIN_OT_create.bl_idname, icon='LINKED')


class ECHAIN_PT_chain(ECHAIN_PT_base, Panel):
    bl_idname = "ECHAIN_PT_chain"
    bl_label = "Selected Energy Chain"

    @classmethod
    def poll(cls, context):
        return chain_of(context.active_object) is not None

    def draw(self, context):
        chain = chain_of(context.active_object)
        s = chain.energy_chain
        layout = self.layout
        col = layout.column(align=True)
        col.label(text=chain.name, icon='LINKED')
        col.label(text="Fixed: " + (chain.parent.name if chain.parent else "none"), icon='PINNED')
        numbers = layout_numbers(chain, context.scene)
        if numbers is not None:
            travel, radius, reach, links = numbers
            col.label(text="%d links, loop radius %.0f mm" % (links, radius), icon='INFO')
            ok = abs(travel) <= reach
            col.label(text="Travel %.0f mm of +-%.0f mm" % (travel, reach),
                      icon='CHECKMARK' if ok else 'ERROR')
            if not ok:
                col.label(text="Too short for this position: raise Length", icon='ERROR')
            if radius < s.height:
                col.label(text="Ends very close across: loop is tight", icon='ERROR')

        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(s, "moving_end")
        col = layout.column(align=True)
        col.prop(s, "length")
        col.prop(s, "pitch")
        layout.prop(s, "travel_axis")
        col = layout.column(align=True)
        col.prop(s, "link_source")
        if s.link_source == 'CUSTOM':
            col.prop(s, "custom_link")
        else:
            col.prop(s, "width")
            col.prop(s, "height")
            col.prop(s, "plate")
            col.prop(s, "material")
        layout.prop(s, "start_offset")
        layout.prop(s, "end_offset")

        box = layout.box()
        box.label(text="End Pieces", icon='SNAP_FACE_CENTER')
        box.prop(s, "end_piece")
        box.prop(s, "end_piece_moving")
        for end in ("fixed", "moving"):
            row = box.row(heading="Fixed End" if end == "fixed" else "Moving End")
            row.prop(s, "use_piece_" + end, text="Use")
            sub = row.row()
            sub.active = getattr(s, "use_piece_" + end)
            sub.prop(s, "flip_piece_" + end)
        for part in {p for p, _flip in end_pieces(chain) if p is not None}:
            if not part.energy_chain.hook_set:
                box.label(text="%s: hook not set yet" % part.name, icon='ERROR')
                box.label(text="Edit Mode: select its pin bore > Set Hook")
            elif piece_axes(part) is None:
                box.label(text="%s: Toward Chain and Pin Axis are parallel" % part.name, icon='ERROR')

        layout.use_property_split = False
        layout.operator(ECHAIN_OT_fit_length.bl_idname, icon='FULLSCREEN_ENTER')
        layout.operator(ECHAIN_OT_delete.bl_idname, icon='TRASH')


def draw_hook_settings(layout, part):
    ps = part.energy_chain
    layout.use_property_split = True
    layout.use_property_decorate = False
    col = layout.column()
    col.prop(ps, "hook")
    col.prop(ps, "hook_forward")
    col.prop(ps, "hook_pin")
    if piece_axes(part) is None:
        col.label(text="Toward Chain and Pin Axis must differ", icon='ERROR')


class ECHAIN_PT_piece(ECHAIN_PT_base, Panel):
    bl_idname = "ECHAIN_PT_piece"
    bl_label = "Energy Chain End Piece"

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            return False
        return obj.energy_chain.hook_set or any(
            obj in (c.energy_chain.end_piece, c.energy_chain.end_piece_moving) for c in all_chains())

    def draw(self, context):
        part = context.active_object
        layout = self.layout
        if not part.energy_chain.hook_set:
            layout.label(text="Hook not set yet", icon='ERROR')
        layout.label(text="Tab into Edit Mode, select the pin bore,", icon='INFO')
        layout.label(text="then press Set Hook from Selection")
        draw_hook_settings(layout, part)


class ECHAIN_PT_piece_edit(Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Cable"
    bl_context = "mesh_edit"
    bl_idname = "ECHAIN_PT_piece_edit"
    bl_label = "Energy Chain End Piece"

    def draw(self, context):
        part = context.edit_object
        layout = self.layout
        col = layout.column(align=True)
        col.label(text="Select the rim of the pin bore", icon='INFO')
        col.label(text="(one side is enough), then:")
        row = layout.row()
        row.scale_y = 1.4
        row.operator(ECHAIN_OT_set_hook.bl_idname, icon='SNAP_FACE_CENTER')
        if part is not None and part.energy_chain.hook_set:
            draw_hook_settings(layout, part)


def draw_context_menu(self, context):
    if len(context.selected_objects) == 2:
        self.layout.operator(ECHAIN_OT_create.bl_idname, icon='LINKED')


classes = (
    ECHAIN_ObjectProps,
    ECHAIN_SceneProps,
    ECHAIN_OT_create,
    ECHAIN_OT_fit_length,
    ECHAIN_OT_delete,
    ECHAIN_OT_set_hook,
    ECHAIN_PT_create,
    ECHAIN_PT_chain,
    ECHAIN_PT_piece,
    ECHAIN_PT_piece_edit,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.energy_chain = PointerProperty(type=ECHAIN_ObjectProps)
    bpy.types.Scene.energy_chain_defaults = PointerProperty(type=ECHAIN_SceneProps)
    bpy.types.VIEW3D_MT_object_context_menu.append(draw_context_menu)


def unregister():
    bpy.types.VIEW3D_MT_object_context_menu.remove(draw_context_menu)
    del bpy.types.Scene.energy_chain_defaults
    del bpy.types.Object.energy_chain
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
