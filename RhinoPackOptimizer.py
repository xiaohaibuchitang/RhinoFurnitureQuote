#! python 3
# -*- coding: utf-8 -*-
"""
RhinoPackOptimizer 1.6.1

Rhino 8 / Python 3 家具板件智能包装脚本式插件。

核心承诺：
1. 只读取源模型，不炸开、不移动、不删除源对象。
2. Group / Block 的全部成员作为一个不可拆包装单元；输出副本重新成组。
3. 多顺序、多评分候选择优：先压低层数和总高度，再平衡利用率与整齐度。
4. 稀有厚度小板/条子最后扫描真实三维空隙，放不下才增高。
5. Z 轴不增加安全间隙；安全间隙只应用于 XY 平面。

Rhino 按钮命令：
! _-ScriptEditor _Run "C:\\RhinoScripts\\RhinoPackOptimizer\\RhinoPackOptimizer.py"
"""

import json
import math
import traceback
from collections import Counter, defaultdict

import Rhino
import Rhino.Geometry as rg
import Rhino.DocObjects as rd
import Rhino.UI
import Eto.Drawing as drawing
import Eto.Forms as forms
import System
import rhinoscriptsyntax as rs
import scriptcontext as sc


PLUGIN_NAME = "RhinoPackOptimizer"
PLUGIN_VERSION = "1.6.2"
EPS = 1e-7
MIN_LAYER_FILL_RATIO = 0.60
MIN_SUPPORT_RATIO = 0.70

LAYER_STACK = "RPO_01_包装板件"
LAYER_BOX = "RPO_02_包装外框"
LAYER_LABEL = "RPO_03_标签尺寸"
LAYER_HARDWARE = "RPO_04_五金预留"
OUTPUT_LAYERS = (LAYER_STACK, LAYER_BOX, LAYER_LABEL, LAYER_HARDWARE)


def _new_textbox(value):
    box = forms.TextBox()
    box.Text = str(value)
    return box


def _new_label(text):
    label = forms.Label()
    label.Text = str(text)
    label.VerticalAlignment = forms.VerticalAlignment.Center
    return label


def _new_checkbox(text, checked=False):
    checkbox = forms.CheckBox()
    checkbox.Text = str(text)
    checkbox.Checked = bool(checked)
    return checkbox


def _new_button(text):
    button = forms.Button()
    button.Text = str(text)
    return button


def _float_or_raise(text, label, minimum=0.0):
    try:
        value = float(str(text).strip())
    except Exception:
        raise ValueError("%s 必须是数字。" % label)
    if value < minimum:
        raise ValueError("%s 不能小于 %s。" % (label, minimum))
    return value


def _mm_to_model(value_mm):
    scale = Rhino.RhinoMath.UnitScale(
        Rhino.UnitSystem.Millimeters, sc.doc.ModelUnitSystem
    )
    return float(value_mm) * float(scale)


def _model_to_mm(value):
    scale = Rhino.RhinoMath.UnitScale(
        sc.doc.ModelUnitSystem, Rhino.UnitSystem.Millimeters
    )
    return float(value) * float(scale)


def _format_mm(value):
    return "%.1f" % _model_to_mm(value)


class Settings(object):
    def __init__(self):
        # 固定为0，不再占用参数面板空间。
        self.gap_mm = 0.0
        self.outer_margin_mm = 0.0
        self.allow_rotate = True
        # 包装时始终保持组合；False 只供单板尺寸读取的内部调用。
        self.preserve_groups = True
        self.special_gap_fill = True
        self.thin_last = True
        # none=无；included=有且计入内容；reserve=仅预留占位。
        self.hardware_mode = "reserve"
        self.reserve_hardware = True
        self.hardware_length_mm = 300.0
        self.hardware_width_mm = 180.0
        self.hardware_height_mm = 80.0
        self.draw_package_box = True
        # 单件名称在家具项目中通常很长，默认关闭以避免遮挡包装视图。
        self.show_labels = False
        self.clear_previous = True
        self.output_mode = 0  # 0=原模型右侧，1=世界原点，2=运行后指定点

    @property
    def gap(self):
        return _mm_to_model(self.gap_mm)

    @property
    def outer_margin(self):
        return _mm_to_model(self.outer_margin_mm)


class Part(object):
    """一个不可再拆的包装单元；其 geometry 全部是内存中的独立副本。"""

    def __init__(self, name, geometries, source_ids=None):
        self.name = str(name)
        self.geometries = list(geometries or [])
        self.source_ids = list(source_ids or [])
        self.length = 0.0
        self.width = 0.0
        self.height = 0.0
        self.obstacles = []
        self.base_score = 0.0
        self.category = "regular"

    @property
    def area(self):
        return self.length * self.width

    @property
    def volume(self):
        if self.obstacles:
            return sum(max(0.0, b.Volume) for b in self.obstacles)
        return self.length * self.width * self.height

    @property
    def aspect(self):
        return self.length / max(self.width, EPS)


class Rect(object):
    def __init__(self, x, y, width, height):
        self.x = float(x)
        self.y = float(y)
        self.width = float(width)
        self.height = float(height)

    @property
    def right(self):
        return self.x + self.width

    @property
    def top(self):
        return self.y + self.height

    @property
    def area(self):
        return max(0.0, self.width) * max(0.0, self.height)

    def contains(self, other):
        return (
            other.x >= self.x - EPS
            and other.y >= self.y - EPS
            and other.right <= self.right + EPS
            and other.top <= self.top + EPS
        )

    def intersects(self, other):
        return not (
            other.x >= self.right - EPS
            or other.right <= self.x + EPS
            or other.y >= self.top - EPS
            or other.top <= self.y + EPS
        )


class Box3(object):
    def __init__(self, x, y, z, length, width, height):
        self.x = float(x)
        self.y = float(y)
        self.z = float(z)
        self.length = float(length)
        self.width = float(width)
        self.height = float(height)

    @property
    def right(self):
        return self.x + self.length

    @property
    def back(self):
        return self.y + self.width

    @property
    def top(self):
        return self.z + self.height

    @property
    def Volume(self):
        return max(0.0, self.length * self.width * self.height)


class PlacedItem(object):
    def __init__(self, part, x, y, z, rotated=False, virtual=False):
        self.part = part
        self.x = float(x)
        self.y = float(y)
        self.z = float(z)
        self.rotated = bool(rotated)
        self.virtual = bool(virtual)

    @property
    def length(self):
        return self.part.width if self.rotated else self.part.length

    @property
    def width(self):
        return self.part.length if self.rotated else self.part.width

    @property
    def height(self):
        return self.part.height

    @property
    def top(self):
        return self.z + self.height

    def overall_box(self):
        return Box3(self.x, self.y, self.z, self.length, self.width, self.height)

    def obstacle_boxes(self):
        boxes = []
        source = self.part.obstacles or [
            Box3(0.0, 0.0, 0.0, self.part.length, self.part.width, self.part.height)
        ]
        for box in source:
            if self.rotated:
                # 90 度逆时针旋转后向 +X 平移 width，使局部坐标仍从 0 开始。
                x = self.x + self.part.width - (box.y + box.width)
                y = self.y + box.x
                length = box.width
                width = box.length
            else:
                x = self.x + box.x
                y = self.y + box.y
                length = box.length
                width = box.width
            boxes.append(Box3(x, y, self.z + box.z, length, width, box.height))
        return boxes


class PackResult(object):
    def __init__(self):
        self.placements = []
        self.base_length = 0.0
        self.base_width = 0.0
        self.content_height = 0.0
        self.warnings = []
        self.stats = {}


def _duplicate_geometry(geometry):
    if geometry is None:
        return None
    try:
        return geometry.Duplicate()
    except Exception:
        try:
            return geometry.DuplicateGeometry()
        except Exception:
            return None


def _combined_bbox(geometries):
    bbox = rg.BoundingBox.Empty
    found = False
    for geometry in geometries:
        if geometry is None:
            continue
        current = geometry.GetBoundingBox(True)
        if current.IsValid:
            if not found:
                bbox = current
                found = True
            else:
                bbox.Union(current)
    return bbox if found else rg.BoundingBox.Unset


def _instance_geometries(instance_object, parent_transform=None, depth=0):
    """递归复制 Block 内部几何，返回真实独立副本，不向文档写入对象。"""
    if instance_object is None or depth > 16:
        return []
    transform = instance_object.InstanceXform
    if parent_transform is not None:
        transform = parent_transform * transform
    result = []
    definition = instance_object.InstanceDefinition
    if definition is None:
        return result
    for child in definition.GetObjects():
        if isinstance(child, rd.InstanceObject):
            result.extend(_instance_geometries(child, transform, depth + 1))
            continue
        geometry = _duplicate_geometry(child.Geometry)
        if geometry is None:
            continue
        geometry.Transform(transform)
        result.append(geometry)
    return result


def _object_geometries(rhino_object):
    if rhino_object is None:
        return []
    if isinstance(rhino_object, rd.InstanceObject):
        return _instance_geometries(rhino_object)
    geometry = _duplicate_geometry(rhino_object.Geometry)
    return [geometry] if geometry is not None else []


def _group_indices(rhino_object):
    try:
        indices = list(rhino_object.Attributes.GetGroupList() or [])
    except Exception:
        indices = []
    return tuple(sorted(set(int(index) for index in indices)))


def expand_group_selection(object_ids, document=None):
    """选中 Group 任一成员时，递归补齐重叠 Group 的全部活动成员。"""
    document = document or sc.doc
    members_by_group = defaultdict(list)
    settings = rd.ObjectEnumeratorSettings()
    settings.ActiveObjects = True
    for obj in document.Objects.GetObjectList(settings):
        for group_index in _group_indices(obj):
            members_by_group[group_index].append(obj)

    expanded = []
    seen = set()
    for object_id in object_ids:
        obj = document.Objects.FindId(object_id)
        if obj is not None and str(obj.Id) not in seen:
            seen.add(str(obj.Id))
            expanded.append(obj)
    cursor = 0
    while cursor < len(expanded):
        obj = expanded[cursor]
        cursor += 1
        for group_index in _group_indices(obj):
            for member in members_by_group[group_index]:
                member_id = str(member.Id)
                if member_id not in seen:
                    seen.add(member_id)
                    expanded.append(member)
    return [obj.Id for obj in expanded]


def collect_parts(object_ids, preserve_groups=True, document=None):
    """把选中对象转成包装单元；整个过程只复制到内存。"""
    document = document or sc.doc
    if preserve_groups:
        object_ids = expand_group_selection(object_ids, document)
    objects = []
    for object_id in object_ids:
        obj = document.Objects.FindId(object_id)
        if obj is not None:
            objects.append(obj)

    units = []
    if preserve_groups:
        members_by_group = defaultdict(list)
        for obj in objects:
            for group_index in _group_indices(obj):
                members_by_group[group_index].append(obj)
        seen = set()
        for obj in objects:
            if str(obj.Id) in seen:
                continue
            members = []
            component_groups = set()
            pending = [obj]
            while pending:
                member = pending.pop()
                if str(member.Id) in seen:
                    continue
                seen.add(str(member.Id))
                members.append(member)
                for group_index in _group_indices(member):
                    component_groups.add(group_index)
                    pending.extend(members_by_group[group_index])
            geometries = []
            source_ids = []
            for member in members:
                member_geometries = _object_geometries(member)
                if not member_geometries:
                    raise ValueError(
                        "组合包含无法复制的对象，已停止包装：%s" % str(member.Id)
                    )
                geometries.extend(member_geometries)
                source_ids.append(member.Id)
            if component_groups:
                name = "组合_%s" % min(component_groups)
            else:
                name = obj.Attributes.Name or "部件_%s" % str(obj.Id)[:8]
            units.append(Part(name, geometries, source_ids))
    else:
        for obj in objects:
            geometries = _object_geometries(obj)
            if isinstance(obj, rd.InstanceObject):
                for index, geometry in enumerate(geometries):
                    units.append(
                        Part(
                            "Block_%s_%02d" % (str(obj.Id)[:8], index + 1),
                            [geometry],
                            [obj.Id],
                        )
                    )
            elif geometries:
                name = obj.Attributes.Name or "部件_%s" % str(obj.Id)[:8]
                units.append(Part(name, geometries, [obj.Id]))
    return units


def _as_brep(geometry):
    if isinstance(geometry, rg.Brep):
        return geometry
    if isinstance(geometry, rg.Extrusion):
        try:
            return geometry.ToBrep()
        except Exception:
            return None
    return None


def _try_face_plane(face, tolerance):
    try:
        result = face.TryGetPlane(tolerance)
        if isinstance(result, tuple):
            return result[1] if result[0] else None
    except Exception:
        pass
    return None


def _candidate_alignment_planes(geometries):
    candidates = [rg.Plane.WorldXY]
    tolerance = max(sc.doc.ModelAbsoluteTolerance, _mm_to_model(0.01))
    scored = []
    for geometry in geometries:
        brep = _as_brep(geometry)
        if brep is None:
            continue
        for face in brep.Faces:
            plane = _try_face_plane(face, tolerance)
            if plane is None:
                continue
            try:
                props = rg.AreaMassProperties.Compute(face)
                area = props.Area if props else 0.0
            except Exception:
                area = 0.0
            longest = None
            longest_length = 0.0
            try:
                for edge_index in face.AdjacentEdges():
                    edge = brep.Edges[edge_index]
                    chord = edge.PointAtEnd - edge.PointAtStart
                    length = chord.Length
                    if length > longest_length + EPS:
                        longest = chord
                        longest_length = length
            except Exception:
                longest = None
            if longest is None or not longest.Unitize():
                longest = rg.Vector3d(plane.XAxis)
                longest.Unitize()
            normal = rg.Vector3d(plane.Normal)
            normal.Unitize()
            # 去掉长边在法向上的数值误差。
            longest = longest - normal * (longest * normal)
            if not longest.Unitize():
                continue
            y_axis = rg.Vector3d.CrossProduct(normal, longest)
            if not y_axis.Unitize():
                continue
            scored.append((area, rg.Plane(plane.Origin, longest, y_axis)))
    scored.sort(key=lambda item: item[0], reverse=True)
    for _, plane in scored[:12]:
        duplicate = False
        for existing in candidates:
            if (
                abs(existing.XAxis * plane.XAxis) > 0.9995
                and abs(existing.Normal * plane.Normal) > 0.9995
            ):
                duplicate = True
                break
        if not duplicate:
            candidates.append(plane)
    return candidates


def _transformed_duplicates(geometries, transform):
    result = []
    for geometry in geometries:
        duplicate = _duplicate_geometry(geometry)
        if duplicate is None:
            continue
        if not duplicate.Transform(transform):
            continue
        result.append(duplicate)
    return result


def standardize_part(part):
    """选择最薄方向为 Z、最长平面方向为 X，并将局部包络归一到原点。"""
    if not part.geometries:
        return False
    best = None
    for plane in _candidate_alignment_planes(part.geometries):
        transform = rg.Transform.PlaneToPlane(plane, rg.Plane.WorldXY)
        trial = _transformed_duplicates(part.geometries, transform)
        bbox = _combined_bbox(trial)
        if not bbox.IsValid:
            continue
        dx = bbox.Max.X - bbox.Min.X
        dy = bbox.Max.Y - bbox.Min.Y
        dz = bbox.Max.Z - bbox.Min.Z
        if min(dx, dy, dz) <= EPS:
            continue
        score = (dz, dx * dy, max(dx, dy), min(dx, dy))
        if best is None or score < best[0]:
            best = (score, transform, dx, dy)
    if best is None:
        return False

    _, transform, dx, dy = best
    aligned = _transformed_duplicates(part.geometries, transform)
    if dx < dy:
        rotation = rg.Transform.Rotation(
            math.pi * 0.5, rg.Vector3d.ZAxis, rg.Point3d.Origin
        )
        aligned = _transformed_duplicates(aligned, rotation)

    bbox = _combined_bbox(aligned)
    if not bbox.IsValid:
        return False
    translation = rg.Transform.Translation(-bbox.Min.X, -bbox.Min.Y, -bbox.Min.Z)
    normalized = _transformed_duplicates(aligned, translation)
    bbox = _combined_bbox(normalized)
    if not bbox.IsValid:
        return False

    part.geometries = normalized
    part.length = bbox.Max.X - bbox.Min.X
    part.width = bbox.Max.Y - bbox.Min.Y
    part.height = bbox.Max.Z - bbox.Min.Z
    if part.length < part.width:
        # 理论上前面已处理；保留这个兜底避免数值问题。
        rotation = rg.Transform.Rotation(
            math.pi * 0.5, rg.Vector3d.ZAxis, rg.Point3d.Origin
        )
        rotated = _transformed_duplicates(part.geometries, rotation)
        bbox2 = _combined_bbox(rotated)
        move = rg.Transform.Translation(-bbox2.Min.X, -bbox2.Min.Y, -bbox2.Min.Z)
        part.geometries = _transformed_duplicates(rotated, move)
        bbox = _combined_bbox(part.geometries)
        part.length = bbox.Max.X - bbox.Min.X
        part.width = bbox.Max.Y - bbox.Min.Y
        part.height = bbox.Max.Z - bbox.Min.Z

    obstacles = []
    for geometry in part.geometries:
        item_bbox = geometry.GetBoundingBox(True)
        if item_bbox.IsValid:
            obstacles.append(
                Box3(
                    item_bbox.Min.X,
                    item_bbox.Min.Y,
                    item_bbox.Min.Z,
                    item_bbox.Max.X - item_bbox.Min.X,
                    item_bbox.Max.Y - item_bbox.Min.Y,
                    item_bbox.Max.Z - item_bbox.Min.Z,
                )
            )
    part.obstacles = obstacles
    return part.length > EPS and part.width > EPS and part.height > EPS


class MaxRectsLayer(object):
    """保持正交和齐平倾向的二维剩余矩形装箱器。"""

    def __init__(self, length, width, gap):
        self.length = float(length)
        self.width = float(width)
        self.gap = max(0.0, float(gap))
        self.free = [Rect(0.0, 0.0, self.length + self.gap, self.width + self.gap)]
        self.used = []

    def clone(self):
        other = MaxRectsLayer(self.length, self.width, self.gap)
        other.free = [Rect(r.x, r.y, r.width, r.height) for r in self.free]
        other.used = [Rect(r.x, r.y, r.width, r.height) for r in self.used]
        return other

    def _prune(self):
        valid = [r for r in self.free if r.width > EPS and r.height > EPS]
        result = []
        for i, current in enumerate(valid):
            contained = False
            for j, other in enumerate(valid):
                if i != j and other.contains(current):
                    contained = True
                    break
            if not contained:
                result.append(current)
        self.free = result

    def occupy(self, x, y, length, width, record_used=True):
        used = Rect(x, y, length + self.gap, width + self.gap)
        new_free = []
        for free in self.free:
            if not free.intersects(used):
                new_free.append(free)
                continue
            if used.x > free.x + EPS:
                new_free.append(Rect(free.x, free.y, used.x - free.x, free.height))
            if used.right < free.right - EPS:
                new_free.append(
                    Rect(used.right, free.y, free.right - used.right, free.height)
                )
            if used.y > free.y + EPS:
                new_free.append(Rect(free.x, free.y, free.width, used.y - free.y))
            if used.top < free.top - EPS:
                new_free.append(
                    Rect(free.x, used.top, free.width, free.top - used.top)
                )
        self.free = new_free
        self._prune()

        if record_used:
            self.used.append(Rect(x, y, length, width))

    @staticmethod
    def _overlap_1d(a0, a1, b0, b1):
        return max(0.0, min(a1, b1) - max(a0, b0))

    def _contact_and_alignment(self, x, y, length, width):
        right = x + length
        top = y + width
        contact = 0.0
        aligned_edges = 0

        if abs(x) <= EPS:
            contact += width
            aligned_edges += 1
        if abs(y) <= EPS:
            contact += length
            aligned_edges += 1
        if abs(right - self.length) <= EPS:
            contact += width
            aligned_edges += 1
        if abs(top - self.width) <= EPS:
            contact += length
            aligned_edges += 1

        for used in self.used:
            # 实际板件之间隔着 gap；把 gap 两侧视为接触边，奖励长边贴合。
            if abs(x - (used.right + self.gap)) <= EPS or abs(
                right + self.gap - used.x
            ) <= EPS:
                contact += self._overlap_1d(y, top, used.y, used.top)
            if abs(y - (used.top + self.gap)) <= EPS or abs(
                top + self.gap - used.y
            ) <= EPS:
                contact += self._overlap_1d(x, right, used.x, used.right)

            # 同起点和终点形成整齐行列，即使并未相邻也作为次级奖励。
            for first, second in (
                (x, used.x),
                (right, used.right),
                (y, used.y),
                (top, used.top),
            ):
                if abs(first - second) <= EPS:
                    aligned_edges += 1
        perimeter = max(2.0 * (length + width), EPS)
        return contact / perimeter, aligned_edges

    def find(
        self,
        part,
        allow_rotate=True,
        heuristic="balanced",
        rotation_policy="auto",
    ):
        orientations = [(part.length, part.width, False)]
        if allow_rotate and abs(part.length - part.width) > EPS:
            orientations.append((part.width, part.length, True))
        best = None
        for free in self.free:
            for length, width, rotated in orientations:
                padded_l = length + self.gap
                padded_w = width + self.gap
                if padded_l > free.width + EPS or padded_w > free.height + EPS:
                    continue
                if free.x + length > self.length + EPS:
                    continue
                if free.y + width > self.width + EPS:
                    continue
                waste = free.area - padded_l * padded_w
                short_left = min(free.width - padded_l, free.height - padded_w)
                long_left = max(free.width - padded_l, free.height - padded_w)
                contact, aligned = self._contact_and_alignment(
                    free.x, free.y, length, width
                )
                values = {
                    "waste": round(waste, 9),
                    "short": round(short_left, 9),
                    "long": round(long_left, 9),
                    "contact": -round(contact, 7),
                    "aligned": -int(aligned),
                    "y": round(free.y, 9),
                    "x": round(free.x, 9),
                    "rotated": 1 if rotated else 0,
                }
                # 长条件采用用户指定的硬优先级：先让长边沿包装短轴 Y
                # 排布（即旋转90°）；只有该方向没有可用候选时才退回长轴 X。
                if allow_rotate and part.aspect >= 3.0:
                    rotation_rank = 0 if rotated else 1
                elif rotation_policy == "prefer_rotated":
                    rotation_rank = 0 if rotated else 1
                elif rotation_policy == "alternate":
                    prefer_rotated = sum(ord(char) for char in part.name) % 2 == 0
                    rotation_rank = 0 if rotated == prefer_rotated else 1
                else:
                    rotation_rank = 0
                if heuristic == "area":
                    score = (
                        rotation_rank,
                        values["waste"], values["short"], values["contact"],
                        values["aligned"], values["y"], values["x"],
                        values["rotated"],
                    )
                elif heuristic == "short_side":
                    score = (
                        rotation_rank,
                        values["short"], values["long"], values["waste"],
                        values["contact"], values["y"], values["x"],
                        values["rotated"],
                    )
                elif heuristic == "bottom_left":
                    score = (
                        rotation_rank,
                        values["y"], values["x"], values["waste"],
                        values["contact"], values["aligned"], values["rotated"],
                    )
                elif heuristic == "contact":
                    score = (
                        rotation_rank,
                        values["contact"], values["aligned"], values["waste"],
                        values["short"], values["y"], values["x"],
                        values["rotated"],
                    )
                else:
                    score = (
                        rotation_rank,
                        values["short"], values["waste"], values["contact"],
                        values["aligned"], values["y"], values["x"],
                        values["rotated"],
                    )
                if best is None or score < best[0]:
                    best = (score, free.x, free.y, length, width, rotated)
        return best

    def insert(
        self,
        part,
        allow_rotate=True,
        heuristic="balanced",
        rotation_policy="auto",
    ):
        candidate = self.find(
            part, allow_rotate, heuristic, rotation_policy
        )
        if candidate is None:
            return None
        _, x, y, length, width, rotated = candidate
        self.occupy(x, y, length, width)
        return x, y, rotated


def _packing_order_variants(items):
    """生成多种确定性顺序；不使用随机数，保证同一模型结果可重复。"""
    source = list(items)
    key_specs = [
        (
            "balanced_big_first",
            lambda p: (
                1 if p.aspect >= 4.0 else 0,
                -min(p.length, p.width),
                -p.area,
                -p.length,
                p.name,
            ),
        ),
        ("area", lambda p: (-p.area, -min(p.length, p.width), -p.length, p.name)),
        ("long_side", lambda p: (-p.length, -p.width, -p.area, p.name)),
        ("wide_side", lambda p: (-p.width, -p.length, -p.area, p.name)),
        (
            "perimeter",
            lambda p: (-(p.length + p.width), -p.area, -p.width, p.name),
        ),
        (
            "strips_last",
            lambda p: (
                1 if p.aspect >= 4.0 else 0,
                -p.area,
                -p.width,
                -p.length,
                p.name,
            ),
        ),
    ]
    variants = []
    seen = set()
    for name, key in key_specs:
        ordered = sorted(source, key=key)
        signature = tuple(id(part) for part in ordered)
        if signature not in seen:
            seen.add(signature)
            variants.append((name, ordered))
    return variants


def _layer_quality(layer, placements):
    used = list(layer.used)
    if not used:
        return {
            "compact_void": 0.0,
            "line_count": 0,
            "fragment_count": len(layer.free),
            "contact": 0.0,
            "rotations": 0,
            "fill_ratio": 0.0,
        }

    max_right = max(rect.right for rect in used)
    max_top = max(rect.top for rect in used)
    used_area = sum(rect.area for rect in used)
    compact_void = max(0.0, max_right * max_top - used_area)

    tolerance = max(EPS, min(layer.length, layer.width) * 1e-8)
    x_lines = set()
    y_lines = set()
    contact = 0.0
    total_perimeter = 0.0
    for rect in used:
        x_lines.add(round(rect.x, 6))
        x_lines.add(round(rect.right, 6))
        y_lines.add(round(rect.y, 6))
        y_lines.add(round(rect.top, 6))
        total_perimeter += 2.0 * (rect.width + rect.height)
        if abs(rect.x) <= tolerance:
            contact += rect.height
        if abs(rect.y) <= tolerance:
            contact += rect.width
        if abs(rect.right - layer.length) <= tolerance:
            contact += rect.height
        if abs(rect.top - layer.width) <= tolerance:
            contact += rect.width

    for index, first in enumerate(used):
        for second in used[index + 1 :]:
            if abs(first.right + layer.gap - second.x) <= tolerance or abs(
                second.right + layer.gap - first.x
            ) <= tolerance:
                contact += MaxRectsLayer._overlap_1d(
                    first.y, first.top, second.y, second.top
                )
            if abs(first.top + layer.gap - second.y) <= tolerance or abs(
                second.top + layer.gap - first.y
            ) <= tolerance:
                contact += MaxRectsLayer._overlap_1d(
                    first.x, first.right, second.x, second.right
                )

    fragment_threshold = layer.length * layer.width * 0.002
    fragment_count = sum(rect.area > fragment_threshold for rect in layer.free)
    rotations = sum(1 for _, _, _, rotated in placements if rotated)
    return {
        "compact_void": compact_void / max(layer.length * layer.width, EPS),
        "line_count": len(x_lines) + len(y_lines),
        "fragment_count": fragment_count,
        "contact": contact / max(total_perimeter, EPS),
        "rotations": rotations,
        "fill_ratio": used_area / max(layer.length * layer.width, EPS),
    }


def _simulate_layer_plan(
    ordered_items,
    base_length,
    base_width,
    gap,
    allow_rotate,
    heuristic,
    rotation_policy="auto",
):
    remaining = list(ordered_items)
    layers = []
    while remaining:
        layer = MaxRectsLayer(base_length, base_width, gap)
        placed = []
        next_remaining = []
        for part in remaining:
            insertion = layer.insert(
                part, allow_rotate, heuristic, rotation_policy
            )
            if insertion is None:
                next_remaining.append(part)
            else:
                x, y, rotated = insertion
                placed.append((part, x, y, rotated))
        if not placed:
            break
        layers.append(
            {
                "placements": placed,
                "layer": layer,
                "height": max(part.height for part, _, _, _ in placed),
            }
        )
        remaining = next_remaining
    return layers, remaining


def _structured_orientation(
    part,
    x,
    row_y,
    row_height,
    base_length,
    base_width,
    gap,
    allow_rotate,
    rotation_policy,
):
    """为固定行选择方向；优先不抬高行深，其次减少行尾空白。"""
    orientations = [(part.length, part.width, False)]
    if allow_rotate and abs(part.length - part.width) > EPS:
        orientations.append((part.width, part.length, True))
    best = None
    for length, width, rotated in orientations:
        if x + length > base_length + EPS:
            continue
        new_row_height = max(row_height, width)
        if row_y + new_row_height > base_width + EPS:
            continue
        if allow_rotate and part.aspect >= 3.0:
            rotation_rank = 0 if rotated else 1
        elif rotation_policy == "prefer_rotated":
            rotation_rank = 0 if rotated else 1
        elif rotation_policy == "alternate":
            prefer_rotated = sum(ord(char) for char in part.name) % 2 == 0
            rotation_rank = 0 if rotated == prefer_rotated else 1
        else:
            rotation_rank = 0
        score = (
            rotation_rank,
            0 if width <= row_height + EPS and row_height > EPS else 1,
            round(new_row_height - row_height, 7),
            round(base_length - (x + length), 7),
            round(width, 7),
            1 if rotated else 0,
        )
        if best is None or score < best[0]:
            best = (score, length, width, rotated)
    return best


def _simulate_structured_shelf_plan(
    ordered_items,
    base_length,
    base_width,
    gap,
    allow_rotate,
    rotation_policy="auto",
):
    """每层从(0,0)开始，固定从左到右、从前到后形成连续行。"""
    remaining = list(ordered_items)
    layers = []
    while remaining:
        x = 0.0
        row_y = 0.0
        row_height = 0.0
        row_count = 0
        placed = []
        used_area = 0.0

        while remaining:
            selected = None
            for index, part in enumerate(remaining):
                orientation = _structured_orientation(
                    part,
                    x,
                    row_y,
                    row_height,
                    base_length,
                    base_width,
                    gap,
                    allow_rotate,
                    rotation_policy,
                )
                if orientation is not None:
                    selected = (index, part, orientation)
                    break

            if selected is None:
                if x <= EPS:
                    break
                row_y += row_height + gap
                x = 0.0
                row_height = 0.0
                continue

            index, part, orientation = selected
            _, length, width, rotated = orientation
            if x <= EPS:
                row_count += 1
            placed.append((part, x, row_y, rotated))
            used_area += part.area
            x += length + gap
            row_height = max(row_height, width)
            remaining.pop(index)

        if not placed:
            break
        used_extent_y = row_y + row_height
        layers.append(
            {
                "placements": placed,
                "height": max(part.height for part, _, _, _ in placed),
                "row_count": row_count,
                "used_area": used_area,
                "used_extent_y": used_extent_y,
                "fill_ratio": used_area / max(base_length * base_width, EPS),
            }
        )
    return layers, remaining


def _best_structured_shelf_plan(
    items, base_length, base_width, gap, allow_rotate
):
    """在多种大板优先顺序中选择最少层、最少低利用率层的整齐行方案。"""
    rotation_policies = (
        ("auto",),
        ("auto", "prefer_rotated", "alternate"),
    )[bool(allow_rotate)]
    best = None
    candidate_count = 0
    for order_name, ordered in _packing_order_variants(items):
        for rotation_policy in rotation_policies:
            layers, remaining = _simulate_structured_shelf_plan(
                ordered,
                base_length,
                base_width,
                gap,
                allow_rotate,
                rotation_policy,
            )
            candidate_count += 1
            total_height = sum(layer["height"] for layer in layers)
            dense_layers = [
                layer
                for layer in layers
                if layer["fill_ratio"] >= MIN_LAYER_FILL_RATIO - EPS
            ]
            sparse_layers = [
                layer
                for layer in layers
                if layer["fill_ratio"] < MIN_LAYER_FILL_RATIO - EPS
            ]
            low_fill_layers = len(sparse_layers)
            deferred_area = sum(layer["used_area"] for layer in sparse_layers)
            committed_height = sum(layer["height"] for layer in dense_layers)
            minimum_fill = min(
                [layer["fill_ratio"] for layer in layers] or [0.0]
            )
            row_count = sum(layer["row_count"] for layer in layers)
            used_extent_y = sum(layer["used_extent_y"] for layer in layers)
            rotations = sum(
                1
                for layer in layers
                for _, _, _, rotated in layer["placements"]
                if rotated
            )
            score = (
                len(remaining),
                round(sum(part.area for part in remaining), 7),
                round(deferred_area, 7),
                low_fill_layers,
                round(committed_height, 7),
                len(dense_layers),
                round(total_height, 7),
                len(layers),
                -round(minimum_fill, 7),
                row_count,
                round(used_extent_y, 7),
                rotations,
            )
            candidate = {
                "score": score,
                "metrics": {
                    "total_height": total_height,
                    "committed_height": committed_height,
                    "deferred_area": deferred_area,
                    "layer_count": len(layers),
                    "low_fill_layer_count": low_fill_layers,
                    "minimum_fill_ratio": minimum_fill,
                    "row_count": row_count,
                    "used_extent_y": used_extent_y,
                    "rotations": rotations,
                    "layout": "structured_rows",
                },
                "layers": layers,
                "remaining": remaining,
                "order": order_name,
                "heuristic": "structured_rows",
                "rotation_policy": rotation_policy,
                "candidate_count": candidate_count,
            }
            if best is None or candidate["score"] < best["score"]:
                best = candidate
    if best is not None:
        best["candidate_count"] = candidate_count
    return best


def _plan_score(layers, remaining, base_length, base_width):
    qualities = [
        _layer_quality(layer_data["layer"], layer_data["placements"])
        for layer_data in layers
    ]
    total_height = sum(layer_data["height"] for layer_data in layers)
    remaining_area = sum(part.area for part in remaining)
    compact_void = sum(item["compact_void"] for item in qualities)
    line_count = sum(item["line_count"] for item in qualities)
    fragments = sum(item["fragment_count"] for item in qualities)
    rotations = sum(item["rotations"] for item in qualities)
    contact = sum(item["contact"] for item in qualities)

    # 高利用率是硬目标：未放下、总高度、层数优先；只有这些相同时才比较整齐度。
    score = (
        len(remaining),
        round(remaining_area, 7),
        round(total_height, 7),
        len(layers),
        round(compact_void, 7),
        line_count,
        fragments,
        rotations,
        -round(contact, 7),
    )
    metrics = {
        "total_height": total_height,
        "layer_count": len(layers),
        "compact_void": compact_void,
        "line_count": line_count,
        "fragment_count": fragments,
        "rotations": rotations,
        "contact": contact,
        "utilization": (
            sum(
                part.area * part.height
                for layer_data in layers
                for part, _, _, _ in layer_data["placements"]
            )
            / max(base_length * base_width * total_height, EPS)
            if total_height > EPS
            else 0.0
        ),
    }
    return score, metrics


def _best_multistart_plan(items, base_length, base_width, gap, allow_rotate):
    heuristics = ("balanced", "area", "short_side", "contact", "bottom_left")
    rotation_policies = (
        ("auto",),
        ("auto", "prefer_rotated", "alternate"),
    )[bool(allow_rotate)]
    # 超大项目仍保持多方案，但缩减候选数以控制 Rhino 主线程等待时间。
    order_variants = _packing_order_variants(items)
    if len(items) > 80:
        order_variants = order_variants[:4]
        heuristics = heuristics[:3]
        rotation_policies = rotation_policies[:2]

    best = None
    candidate_count = 0
    for order_name, ordered in order_variants:
        for heuristic in heuristics:
            for rotation_policy in rotation_policies:
                layers, remaining = _simulate_layer_plan(
                    ordered,
                    base_length,
                    base_width,
                    gap,
                    allow_rotate,
                    heuristic,
                    rotation_policy,
                )
                score, metrics = _plan_score(
                    layers, remaining, base_length, base_width
                )
                candidate_count += 1
                candidate = {
                    "score": score,
                    "metrics": metrics,
                    "layers": layers,
                    "remaining": remaining,
                    "order": order_name,
                    "heuristic": heuristic,
                    "rotation_policy": rotation_policy,
                    "candidate_count": candidate_count,
                }
                if best is None or candidate["score"] < best["score"]:
                    best = candidate
    if best is not None:
        best["candidate_count"] = candidate_count
    return best


def _best_existing_layer_fill(
    items, existing_layer, allow_rotate
):
    heuristics = ("balanced", "area", "short_side", "contact", "bottom_left")
    rotation_policies = (
        ("auto",),
        ("auto", "prefer_rotated", "alternate"),
    )[bool(allow_rotate)]
    best = None
    candidate_count = 0
    for order_name, ordered in _packing_order_variants(items):
        for heuristic in heuristics:
            for rotation_policy in rotation_policies:
                layer = existing_layer.clone()
                placed = []
                remaining = []
                for part in ordered:
                    insertion = layer.insert(
                        part, allow_rotate, heuristic, rotation_policy
                    )
                    if insertion is None:
                        remaining.append(part)
                    else:
                        x, y, rotated = insertion
                        placed.append((part, x, y, rotated))
                quality = _layer_quality(layer, placed)
                placed_area = sum(part.area for part, _, _, _ in placed)
                score = (
                    -round(placed_area, 7),
                    -len(placed),
                    round(quality["compact_void"], 7),
                    quality["line_count"],
                    quality["fragment_count"],
                    quality["rotations"],
                    -round(quality["contact"], 7),
                )
                candidate_count += 1
                candidate = {
                    "score": score,
                    "quality": quality,
                    "layer": layer,
                    "placements": placed,
                    "remaining": remaining,
                    "order": order_name,
                    "heuristic": heuristic,
                    "rotation_policy": rotation_policy,
                    "candidate_count": candidate_count,
                }
                if best is None or candidate["score"] < best["score"]:
                    best = candidate
    if best is not None:
        best["candidate_count"] = candidate_count
    return best


def _thickness_key(part):
    """以 0.1mm 为粒度统计板厚。"""
    return round(_model_to_mm(part.height), 1)


def _is_thin_25(part):
    return abs(_model_to_mm(part.height) - 2.5) <= 0.4


def _is_strip_or_small(part, base_area):
    width_mm = _model_to_mm(part.width)
    return (
        part.aspect >= 4.0
        or width_mm <= 120.0
        or part.area <= base_area * 0.28
    )


def _fits_footprint(part, length, width, allow_rotate=True):
    if part.length <= length + EPS and part.width <= width + EPS:
        return True
    return bool(
        allow_rotate
        and part.width <= length + EPS
        and part.length <= width + EPS
    )


def _choose_base_and_footprint(parts, allow_rotate=True):
    """优先选面积最大板；若组合件超出则只扩展计算基准，不中断。"""
    if not parts:
        return None, 0.0, 0.0, []
    ordered = sorted(
        parts,
        key=lambda p: (p.area, min(p.length, p.width), p.length),
        reverse=True,
    )
    base = ordered[0]
    length = base.length
    width = base.width
    warnings = []

    if not all(_fits_footprint(p, length, width, allow_rotate) for p in parts):
        # 在所有正交方向中寻找一个能容纳全部单元的最小扩展包络。
        length_a = max(p.length for p in parts)
        width_a = max(p.width for p in parts)
        length_b = max(p.width for p in parts)
        width_b = max(p.length for p in parts)
        if length_a * width_a <= length_b * width_b:
            length, width = length_a, width_a
        else:
            length, width = length_b, width_b
        if length < width:
            length, width = width, length
        warnings.append(
            "存在组合件无法放入最大板长宽，包装基准已扩展到最大组件外包络。"
        )
    return base, length, width, warnings


def _classify_parts(parts, base):
    """分类只影响放置顺序，不改变任何几何。"""
    remaining = [part for part in parts if part is not base]
    thickness_counts = Counter(
        _thickness_key(part) for part in remaining if not _is_thin_25(part)
    )
    rare_keys = set()
    if thickness_counts:
        minimum = min(thickness_counts.values())
        maximum = max(thickness_counts.values())
        if minimum < maximum:
            rare_keys = set(
                key for key, count in thickness_counts.items() if count == minimum
            )

    regular = []
    thin = []
    special = []
    for part in remaining:
        if _is_thin_25(part):
            part.category = "thin_2_5"
            thin.append(part)
        elif (
            _thickness_key(part) in rare_keys
            and _is_strip_or_small(part, max(base.area, EPS))
        ):
            part.category = "special"
            special.append(part)
        else:
            part.category = "regular"
            regular.append(part)

    # 大板不仅看长度，也看宽度和面积；长而窄的条子自然被排到后面。
    def regular_key(part):
        balanced = min(
            part.length / max(base.length, EPS),
            part.width / max(base.width, EPS),
        )
        strip_penalty = 1 if part.aspect >= 4.0 else 0
        return (strip_penalty, -balanced, -part.area, -part.length)

    regular.sort(key=regular_key)
    thin.sort(key=lambda p: (p.area, p.length), reverse=True)
    special.sort(key=lambda p: (p.area, p.length), reverse=True)
    return regular, thin, special, rare_keys


def _part_fill_ratio(part):
    """部件实际障碍包络体积占其整体包络的比例。"""
    envelope = max(part.length * part.width * part.height, EPS)
    return min(1.0, max(0.0, part.volume / envelope))


def _sparse_composite_parts(parts, threshold=0.42):
    """找出会把大量空气一同运输的稀疏组合/装配体。"""
    return [
        part
        for part in parts
        if len(part.obstacles) > 1 and _part_fill_ratio(part) < threshold
    ]


def _pack_same_thickness_layers(
    items,
    base_length,
    base_width,
    start_z,
    gap,
    allow_rotate,
    existing_layer=None,
    existing_z=0.0,
    trace=None,
    stage="",
    deferred_out=None,
    defer_sparse_tail=False,
    sparse_fill_threshold=0.60,
):
    """多起点求解同厚层；低于阈值的整层全部延期到最终回填。"""
    remaining = list(items)
    placements = []
    current_z = float(start_z)

    if existing_layer is not None and remaining:
        best = _best_existing_layer_fill(remaining, existing_layer, allow_rotate)
        if best is not None:
            for part, x, y, rotated in best["placements"]:
                placements.append(PlacedItem(part, x, y, existing_z, rotated))
            remaining = list(best["remaining"])
            if trace is not None:
                trace.append(
                    {
                        "stage": stage or "existing_layer_fill",
                        "candidate_count": best["candidate_count"],
                        "order": best["order"],
                        "heuristic": best["heuristic"],
                        "rotation_policy": best["rotation_policy"],
                        "placed_count": len(best["placements"]),
                        "remaining_count": len(remaining),
                        "quality": best["quality"],
                    }
                )
        return placements, remaining, current_z

    if not remaining:
        return placements, remaining, current_z

    best = _best_structured_shelf_plan(
        remaining, base_length, base_width, gap, allow_rotate
    )
    if best is None:
        return placements, remaining, current_z

    layers_to_place = []
    deferred_items = []
    deferred_layer_ratios = []
    footprint_area = max(base_length * base_width, EPS)
    for layer_data in best["layers"]:
        layer_parts = [item[0] for item in layer_data["placements"]]
        fill_ratio = sum(part.area for part in layer_parts) / footprint_area
        if defer_sparse_tail and fill_ratio < sparse_fill_threshold - EPS:
            deferred_items.extend(layer_parts)
            deferred_layer_ratios.append(fill_ratio)
        else:
            layers_to_place.append(layer_data)
    if deferred_out is not None:
        deferred_out.extend(deferred_items)

    for layer_data in layers_to_place:
        for part, x, y, rotated in layer_data["placements"]:
            placements.append(PlacedItem(part, x, y, current_z, rotated))
        current_z += layer_data["height"]
    remaining = list(best["remaining"])
    if trace is not None:
        trace.append(
            {
                "stage": stage or "same_thickness_layers",
                "candidate_count": best["candidate_count"],
                "order": best["order"],
                "heuristic": best["heuristic"],
                "rotation_policy": best["rotation_policy"],
                "placed_count": sum(
                    len(layer_data["placements"])
                    for layer_data in layers_to_place
                ),
                "remaining_count": len(remaining),
                "deferred_count": len(deferred_items),
                "deferred_layer_count": len(deferred_layer_ratios),
                "deferred_layer_fill_ratios": deferred_layer_ratios,
                "metrics": best["metrics"],
            }
        )
    return placements, remaining, current_z


def _xy_overlap(a, b, gap=0.0):
    return not (
        a.right + gap <= b.x + EPS
        or b.right + gap <= a.x + EPS
        or a.back + gap <= b.y + EPS
        or b.back + gap <= a.y + EPS
    )


def _boxes_collide(a, b, xy_gap=0.0):
    if not _xy_overlap(a, b, xy_gap):
        return False
    return not (a.top <= b.z + EPS or b.top <= a.z + EPS)


def _all_obstacles(placements):
    boxes = []
    for placement in placements:
        boxes.extend(placement.obstacle_boxes())
    return boxes


def _union_rect_area(rectangles):
    """用边界网格精确计算少量轴对齐矩形的并集面积。"""
    if not rectangles:
        return 0.0
    xs = sorted(set([r.x for r in rectangles] + [r.right for r in rectangles]))
    ys = sorted(set([r.y for r in rectangles] + [r.top for r in rectangles]))
    area = 0.0
    for xi in range(len(xs) - 1):
        x0, x1 = xs[xi], xs[xi + 1]
        if x1 - x0 <= EPS:
            continue
        xm = (x0 + x1) * 0.5
        for yi in range(len(ys) - 1):
            y0, y1 = ys[yi], ys[yi + 1]
            if y1 - y0 <= EPS:
                continue
            ym = (y0 + y1) * 0.5
            if any(
                r.x - EPS <= xm <= r.right + EPS
                and r.y - EPS <= ym <= r.top + EPS
                for r in rectangles
            ):
                area += (x1 - x0) * (y1 - y0)
    return area


def _support_ratio(candidate, obstacles):
    if candidate.z <= EPS:
        return 1.0
    supports = []
    for obstacle in obstacles:
        if abs(obstacle.top - candidate.z) > max(EPS, _mm_to_model(0.2)):
            continue
        x0 = max(candidate.x, obstacle.x)
        y0 = max(candidate.y, obstacle.y)
        x1 = min(candidate.right, obstacle.right)
        y1 = min(candidate.back, obstacle.back)
        if x1 > x0 + EPS and y1 > y0 + EPS:
            supports.append(Rect(x0, y0, x1 - x0, y1 - y0))
    supported = _union_rect_area(supports)
    return supported / max(candidate.length * candidate.width, EPS)


def _placement_support_ratio(placement, obstacles):
    """按包装单元真实最低接触面计算支撑率，而不是使用稀疏组件总包络。"""
    moving_boxes = placement.obstacle_boxes()
    if not moving_boxes:
        return 0.0
    bottom = min(box.z for box in moving_boxes)
    if bottom <= EPS:
        return 1.0
    tolerance = max(EPS, _mm_to_model(0.2))
    feet = [
        Rect(box.x, box.y, box.length, box.width)
        for box in moving_boxes
        if abs(box.z - bottom) <= tolerance
    ]
    foot_area = _union_rect_area(feet)
    if foot_area <= EPS:
        return 0.0
    supported = []
    for foot in feet:
        for obstacle in obstacles:
            if abs(obstacle.top - bottom) > tolerance:
                continue
            x0 = max(foot.x, obstacle.x)
            y0 = max(foot.y, obstacle.y)
            x1 = min(foot.right, obstacle.right)
            y1 = min(foot.top, obstacle.back)
            if x1 > x0 + EPS and y1 > y0 + EPS:
                supported.append(Rect(x0, y0, x1 - x0, y1 - y0))
    return _union_rect_area(supported) / max(foot_area, EPS)


def _placement_supports_any(placement, others):
    """判断当前包装单元是否正作为上方单元的直接支撑，避免抽走承重板。"""
    support_boxes = placement.obstacle_boxes()
    tolerance = max(EPS, _mm_to_model(0.2))
    for other in others:
        moving_boxes = other.obstacle_boxes()
        if not moving_boxes:
            continue
        bottom = min(box.z for box in moving_boxes)
        for moving_box in moving_boxes:
            if abs(moving_box.z - bottom) > tolerance:
                continue
            for support_box in support_boxes:
                if (
                    abs(support_box.top - bottom) <= tolerance
                    and _xy_overlap(moving_box, support_box, 0.0)
                ):
                    return True
    return False


def _layer_fill_map(placements, base_length, base_width):
    """按相同Z底面统计层面积；用于锁定不足60%的整层回填候选。"""
    footprint = max(base_length * base_width, EPS)
    areas = defaultdict(float)
    for placement in placements:
        if placement.virtual or placement.part.category in ("base", "hardware"):
            continue
        areas[round(placement.z, 6)] += placement.part.area
    return {
        key: min(1.0, max(0.0, area / footprint))
        for key, area in areas.items()
    }


def _candidate_axis_values(part_length, limit, obstacles, axis, gap=0.0):
    values = [0.0, max(0.0, limit - part_length)]
    for obstacle in obstacles:
        if axis == "x":
            values.append(obstacle.right + gap)
            values.append(obstacle.x - part_length - gap)
        else:
            values.append(obstacle.back + gap)
            values.append(obstacle.y - part_length - gap)
    result = []
    seen = set()
    for value in values:
        if value < -EPS or value + part_length > limit + EPS:
            continue
        value = min(max(0.0, value), max(0.0, limit - part_length))
        key = round(value, 6)
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _find_3d_candidate(
    part,
    placements,
    base_length,
    base_width,
    gap,
    allow_rotate,
    current_height,
    only_existing_volume=True,
    prefer_rear_right=False,
    max_z_exclusive=None,
    minimum_support=MIN_SUPPORT_RATIO,
):
    """扫描由所有障碍物边界构成的真实 3D 空位候选。"""
    obstacles = _all_obstacles(placements)
    z_values = [0.0]
    z_values.extend(obstacle.top for obstacle in obstacles)
    if not only_existing_volume:
        z_values.append(current_height)
    z_values = sorted(set(round(value, 7) for value in z_values))

    orientations = [(part.length, part.width, False)]
    if allow_rotate and abs(part.length - part.width) > EPS:
        orientations.append((part.width, part.length, True))
    best = None
    for length, width, rotated in orientations:
        if length > base_length + EPS or width > base_width + EPS:
            continue
        xs = _candidate_axis_values(length, base_length, obstacles, "x", gap)
        ys = _candidate_axis_values(width, base_width, obstacles, "y", gap)
        for z in z_values:
            if max_z_exclusive is not None and z >= max_z_exclusive - EPS:
                continue
            if only_existing_volume and z + part.height > current_height + EPS:
                continue
            for x in xs:
                for y in ys:
                    candidate_placement = PlacedItem(part, x, y, z, rotated)
                    candidate = candidate_placement.overall_box()
                    if any(
                        _boxes_collide(moving_box, box, gap)
                        for moving_box in candidate_placement.obstacle_boxes()
                        for box in obstacles
                    ):
                        continue
                    support = _placement_support_ratio(
                        candidate_placement, obstacles
                    )
                    if support < minimum_support - EPS:
                        continue
                    new_height = max(current_height, candidate.top)
                    rotation_rank = (
                        0
                        if part.aspect < 3.0 or rotated
                        else 1
                    )
                    if prefer_rear_right:
                        edge_score = (base_length - candidate.right) + (
                            base_width - candidate.back
                        )
                        score = (
                            round(new_height - current_height, 7),
                            rotation_rank,
                            round(z, 7),
                            round(edge_score, 7),
                            1 if rotated else 0,
                            -round(support, 5),
                        )
                    else:
                        # 普通板件从前左角向外连续展开：先贴两个原点边，
                        # 再贴一个原点边，最后才允许落入内部位置。同样不
                        # 增加总高度时，边缘整齐优先于更低但居中的空腔。
                        edge_count = int(candidate.x > EPS) + int(
                            candidate.y > EPS
                        )
                        score = (
                            round(new_height - current_height, 7),
                            rotation_rank,
                            edge_count,
                            round(candidate.x + candidate.y, 7),
                            round(candidate.y, 7),
                            round(candidate.x, 7),
                            round(z, 7),
                            1 if rotated else 0,
                            -round(support, 5),
                        )
                    if best is None or score < best[0]:
                        best = (score, x, y, z, rotated)
    if best is None:
        return None
    _, x, y, z, rotated = best
    return PlacedItem(part, x, y, z, rotated)


def _find_composite_cavity_candidate(
    part,
    placements,
    base_length,
    base_width,
    gap,
    allow_rotate,
    minimum_support=0.45,
):
    """只扫描多构件组合件外包络内部的真实空腔，不搜索普通层间空白。"""
    hosts = [
        placement
        for placement in placements
        if len(placement.part.obstacles) > 1
        and placement.part.category not in ("base", "hardware")
    ]
    if not hosts:
        return None
    all_obstacles = _all_obstacles(placements)
    orientations = [(part.length, part.width, False)]
    if allow_rotate and abs(part.length - part.width) > EPS:
        orientations.append((part.width, part.length, True))
    best = None

    for host in hosts:
        host_boxes = host.obstacle_boxes()
        host_right = host.x + host.length
        host_back = host.y + host.width
        host_top = host.z + host.height
        for length, width, rotated in orientations:
            if length > host.length + EPS or width > host.width + EPS:
                continue
            xs = [host.x, host_right - length]
            ys = [host.y, host_back - width]
            zs = [host.z]
            for obstacle in host_boxes:
                xs.extend((obstacle.right + gap, obstacle.x - length - gap))
                ys.extend((obstacle.back + gap, obstacle.y - width - gap))
                zs.append(obstacle.top)
            xs = sorted(
                set(
                    round(value, 7)
                    for value in xs
                    if value >= host.x - EPS
                    and value + length <= host_right + EPS
                )
            )
            ys = sorted(
                set(
                    round(value, 7)
                    for value in ys
                    if value >= host.y - EPS
                    and value + width <= host_back + EPS
                )
            )
            zs = sorted(
                set(
                    round(value, 7)
                    for value in zs
                    if value >= host.z - EPS
                    and value + part.height <= host_top + EPS
                )
            )
            for z in zs:
                for y in ys:
                    for x in xs:
                        candidate_placement = PlacedItem(
                            part, x, y, z, rotated
                        )
                        candidate = candidate_placement.overall_box()
                        if (
                            candidate.x < host.x - EPS
                            or candidate.y < host.y - EPS
                            or candidate.z < host.z - EPS
                            or candidate.right > host_right + EPS
                            or candidate.back > host_back + EPS
                            or candidate.top > host_top + EPS
                        ):
                            continue
                        if any(
                            _boxes_collide(moving_box, obstacle, gap)
                            for moving_box in candidate_placement.obstacle_boxes()
                            for obstacle in all_obstacles
                        ):
                            continue
                        support = _placement_support_ratio(
                            candidate_placement, all_obstacles
                        )
                        if support < minimum_support - EPS:
                            continue
                        rotation_rank = (
                            0 if part.aspect < 3.0 or rotated else 1
                        )
                        score = (
                            round(z, 7),
                            round((x - host.x) + (y - host.y), 7),
                            rotation_rank,
                            1 if rotated else 0,
                            -round(support, 5),
                            host.part.name,
                        )
                        if best is None or score < best[0]:
                            best = (score, x, y, z, rotated)
    if best is None:
        return None
    _, x, y, z, rotated = best
    return PlacedItem(part, x, y, z, rotated)


def _best_existing_volume_fill(
    items,
    placements,
    base_length,
    base_width,
    gap,
    allow_rotate,
    current_height,
    allow_composite_cavity=True,
):
    """多顺序比较，把一批板件优先放入所有既有三维空位，绝不增高。"""
    source = list(items)
    if not source:
        return [], [], {
            "candidate_count": 0,
            "placed_count": 0,
            "cavity_count": 0,
        }
    best = None
    candidate_count = 0
    for order_name, ordered in _packing_order_variants(source):
        working = list(placements)
        added = []
        remaining = []
        cavity_count = 0
        for part in ordered:
            candidate = None
            mode = "existing_gap"
            if allow_composite_cavity and len(part.obstacles) == 1:
                candidate = _find_composite_cavity_candidate(
                    part,
                    working,
                    base_length,
                    base_width,
                    gap,
                    allow_rotate,
                )
                if candidate is not None:
                    mode = "composite_cavity"
            if candidate is None:
                candidate = _find_3d_candidate(
                    part,
                    working,
                    base_length,
                    base_width,
                    gap,
                    allow_rotate,
                    current_height,
                    only_existing_volume=True,
                    minimum_support=MIN_SUPPORT_RATIO,
                )
            if candidate is None:
                remaining.append(part)
                continue
            working.append(candidate)
            added.append((candidate, mode))
            if mode == "composite_cavity":
                cavity_count += 1
        placed_area = sum(item.part.area for item, _ in added)
        placed_volume = sum(item.part.volume for item, _ in added)
        score = (
            -round(placed_area, 7),
            -len(added),
            -round(placed_volume, 7),
            round(sum(item.z for item, _ in added), 7),
            sum(1 for item, _ in added if item.rotated),
            order_name,
        )
        candidate_count += 1
        candidate_data = {
            "score": score,
            "added": added,
            "remaining": remaining,
            "order": order_name,
            "cavity_count": cavity_count,
        }
        if best is None or candidate_data["score"] < best["score"]:
            best = candidate_data
    if best is None:
        return [], source, {
            "candidate_count": candidate_count,
            "placed_count": 0,
            "cavity_count": 0,
        }
    return (
        [item for item, _ in best["added"]],
        list(best["remaining"]),
        {
            "candidate_count": candidate_count,
            "placed_count": len(best["added"]),
            "cavity_count": best["cavity_count"],
            "order": best["order"],
        },
    )


def _relocate_exposed_parts_to_composite_cavities(
    placements,
    base_length,
    base_width,
    gap,
    allow_rotate,
    max_passes=3,
):
    """把已经排到高层的普通/特殊板重新移入组件空腔，并保护承重板。"""
    working = [
        PlacedItem(
            item.part, item.x, item.y, item.z, item.rotated, item.virtual
        )
        for item in placements
    ]
    moved_ids = set()
    height_before = max([item.top for item in working] or [0.0])
    for _ in range(max(1, int(max_passes))):
        moved_this_pass = 0
        layer_fill = _layer_fill_map(working, base_length, base_width)
        order = sorted(
            range(len(working)),
            key=lambda index: (
                -working[index].z,
                -working[index].part.area,
                working[index].part.name,
            ),
        )
        for index in order:
            placement = working[index]
            if (
                placement.virtual
                or placement.part.category not in ("regular", "special")
                or len(placement.part.obstacles) != 1
                or id(placement.part) in moved_ids
            ):
                continue
            layer_ratio = layer_fill.get(round(placement.z, 6), 1.0)
            if layer_ratio >= MIN_LAYER_FILL_RATIO - EPS:
                continue
            others = working[:index] + working[index + 1 :]
            if _placement_supports_any(placement, others):
                continue
            candidate = _find_composite_cavity_candidate(
                placement.part,
                others,
                base_length,
                base_width,
                gap,
                allow_rotate,
            )
            if candidate is None or candidate.z >= placement.z - EPS:
                continue
            candidate.virtual = placement.virtual
            new_height = max([item.top for item in others] + [candidate.top])
            old_height = max([item.top for item in working] or [0.0])
            if new_height > old_height + EPS:
                continue
            working[index] = candidate
            moved_ids.add(id(placement.part))
            moved_this_pass += 1
        if moved_this_pass == 0:
            break
    height_after = max([item.top for item in working] or [0.0])
    return working, {
        "moved_count": len(moved_ids),
        "height_before": height_before,
        "height_after": height_after,
        "height_saved": max(0.0, height_before - height_after),
        "moved_part_ids": moved_ids,
    }


def _composite_cavity_part_ids(placements):
    """返回已经完整位于组合组件外包络内部的填充件，防止最终压紧把它拉出。"""
    hosts = [
        item
        for item in placements
        if len(item.part.obstacles) > 1
        and item.part.category not in ("base", "hardware")
    ]
    result = set()
    for item in placements:
        if (
            item.virtual
            or len(item.part.obstacles) != 1
            or item.part.category not in ("regular", "special")
        ):
            continue
        box = item.overall_box()
        for host in hosts:
            if host.part is item.part:
                continue
            host_box = host.overall_box()
            if (
                box.x >= host_box.x - EPS
                and box.y >= host_box.y - EPS
                and box.z >= host_box.z - EPS
                and box.right <= host_box.right + EPS
                and box.back <= host_box.back + EPS
                and box.top <= host_box.top + EPS
            ):
                result.add(id(item.part))
                break
    return result


def _pack_fallback_top_layers(
    items,
    base_length,
    base_width,
    start_z,
    gap,
    allow_rotate,
    trace=None,
    stage="special_fallback",
):
    """特殊件无真实空位时，在顶部按外边缘连续行列建立整齐层。"""
    placements = []
    current_z = float(start_z)
    best = _best_structured_shelf_plan(
        list(items), base_length, base_width, gap, allow_rotate
    )
    if best is None:
        return placements, list(items), current_z
    for layer_data in best["layers"]:
        for part, x, y, rotated in layer_data["placements"]:
            placements.append(PlacedItem(part, x, y, current_z, rotated))
        current_z += layer_data["height"]
    remaining = list(best["remaining"])
    if trace is not None:
        trace.append(
            {
                "stage": stage,
                "candidate_count": best["candidate_count"],
                "order": best["order"],
                "heuristic": best["heuristic"],
                "rotation_policy": best["rotation_policy"],
                "placed_count": len(placements),
                "remaining_count": len(remaining),
                "metrics": best["metrics"],
            }
        )
    return placements, remaining, current_z


def _make_virtual_hardware(settings):
    name = "五金飞机盒" if _hardware_mode(settings) == "included" else "五金飞机盒预留"
    part = Part(name, [], [])
    part.length = _mm_to_model(settings.hardware_length_mm)
    part.width = _mm_to_model(settings.hardware_width_mm)
    part.height = _mm_to_model(settings.hardware_height_mm)
    if part.length < part.width:
        part.length, part.width = part.width, part.length
    part.obstacles = [Box3(0.0, 0.0, 0.0, part.length, part.width, part.height)]
    part.category = "hardware"
    return part


def _hardware_mode(settings):
    """兼容旧设置对象，并统一返回 none / included / reserve。"""
    mode = getattr(settings, "hardware_mode", None)
    if mode in ("none", "included", "reserve"):
        return mode
    return "reserve" if getattr(settings, "reserve_hardware", False) else "none"


def _gravity_compress(
    placements,
    solid_envelope_categories=None,
    minimum_support=MIN_SUPPORT_RATIO,
):
    """在零碰撞且达到最低支撑率时向下压缩，避免小支点托起整块长板。"""
    solid_envelope = set(solid_envelope_categories or ())
    fixed = []
    for placement in sorted(placements, key=lambda p: (p.z, -p.part.area)):
        if not fixed:
            placement.z = 0.0
            fixed.append(placement)
            continue
        original_z = max(0.0, placement.z)
        if placement.part.category in solid_envelope:
            fixed_boxes = [
                Box3(
                    item.x,
                    item.y,
                    item.z,
                    item.length,
                    item.width,
                    item.height,
                )
                for item in fixed
            ]
        else:
            fixed_boxes = _all_obstacles(fixed)

        source_boxes = (
            [
                Box3(
                    placement.x,
                    placement.y,
                    placement.z,
                    placement.length,
                    placement.width,
                    placement.height,
                )
            ]
            if placement.part.category in solid_envelope
            else placement.obstacle_boxes()
        )
        local_bottoms = [box.z - placement.z for box in source_boxes]
        z_values = [0.0, original_z]
        for fixed_box in fixed_boxes:
            for local_bottom in local_bottoms:
                z = fixed_box.top - local_bottom
                if -EPS <= z <= original_z + EPS:
                    z_values.append(max(0.0, z))
        z_values = sorted(set(round(value, 7) for value in z_values))

        chosen_z = original_z
        for z in z_values:
            candidate = PlacedItem(
                placement.part,
                placement.x,
                placement.y,
                z,
                placement.rotated,
                placement.virtual,
            )
            moving_boxes = (
                [candidate.overall_box()]
                if placement.part.category in solid_envelope
                else candidate.obstacle_boxes()
            )
            if any(
                _boxes_collide(moving_box, fixed_box, 0.0)
                for moving_box in moving_boxes
                for fixed_box in fixed_boxes
            ):
                continue
            if placement.part.category in solid_envelope:
                support = _support_ratio(candidate.overall_box(), fixed_boxes)
            else:
                support = _placement_support_ratio(candidate, fixed_boxes)
            if support < minimum_support - EPS:
                continue
            chosen_z = z
            break
        placement.z = chosen_z
        fixed.append(placement)
    return fixed


def _refill_lower_3d_gaps(
    placements,
    base_length,
    base_width,
    gap,
    allow_rotate,
    max_passes=3,
    excluded_categories=None,
    top_layer_only=False,
    sparse_layers_only=False,
    layer_fill_threshold=MIN_LAYER_FILL_RATIO,
    minimum_support=MIN_SUPPORT_RATIO,
):
    """把高层部件回填到已有低层空位；整个过程绝不增加原有高度。"""
    excluded = set(excluded_categories or ())
    excluded.add("base")
    working = [
        PlacedItem(
            placement.part,
            placement.x,
            placement.y,
            placement.z,
            placement.rotated,
            placement.virtual,
        )
        for placement in placements
    ]
    original_tops = [placement.top for placement in working]
    original_height = max(original_tops) if original_tops else 0.0
    moved_count = 0

    for _ in range(max(1, int(max_passes))):
        moved_this_pass = 0
        working_height = max([item.top for item in working] or [0.0])
        layer_fill = _layer_fill_map(working, base_length, base_width)
        # 先处理最高层的小件，更容易消掉只由少数小件形成的高度尖峰。
        order = sorted(
            [
                placement
                for placement in working
                if placement.part.category not in excluded
                and (
                    not top_layer_only
                    or placement.top >= working_height - EPS
                )
                and (
                    not sparse_layers_only
                    or layer_fill.get(round(placement.z, 6), 1.0)
                    < layer_fill_threshold - EPS
                )
            ],
            key=lambda placement: (
                -placement.z,
                placement.part.area,
                placement.part.name,
            ),
        )
        for placement in order:
            try:
                index = working.index(placement)
            except ValueError:
                continue
            others = working[:index] + working[index + 1 :]
            if _placement_supports_any(placement, others):
                continue
            candidate = _find_3d_candidate(
                placement.part,
                others,
                base_length,
                base_width,
                gap,
                allow_rotate,
                min(original_height, placement.top),
                only_existing_volume=True,
                max_z_exclusive=placement.z,
                minimum_support=minimum_support,
            )
            if candidate is None or candidate.z >= placement.z - EPS:
                continue
            candidate.virtual = placement.virtual
            # 双保险：回填后的部件顶部不能超过初排总高度。
            if candidate.top > original_height + EPS:
                continue
            working[index] = candidate
            moved_count += 1
            moved_this_pass += 1
        if moved_this_pass == 0:
            break

    final_tops = [placement.top for placement in working]
    final_height = max(final_tops) if final_tops else 0.0
    return working, {
        "moved_count": moved_count,
        "height_before": original_height,
        "height_after": final_height,
        "height_saved": max(0.0, original_height - final_height),
    }


def _edge_compact_xy(
    placements,
    base_length,
    base_width,
    gap,
    excluded_categories=None,
    excluded_part_ids=None,
    max_passes=4,
    minimum_support=MIN_SUPPORT_RATIO,
):
    """保持Z与方向不变，把板件反复向前左边缘及相邻板件压紧。"""
    excluded = set(excluded_categories or ())
    excluded.update(("base", "hardware"))
    excluded_ids = set(excluded_part_ids or ())
    working = [
        PlacedItem(
            placement.part,
            placement.x,
            placement.y,
            placement.z,
            placement.rotated,
            placement.virtual,
        )
        for placement in placements
    ]
    moved_parts = set()
    total_shift = 0.0

    def envelope(item):
        return Box3(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            item.height,
        )

    def valid_candidate(candidate, others):
        if candidate.x < -EPS or candidate.y < -EPS:
            return False
        if candidate.x + candidate.length > base_length + EPS:
            return False
        if candidate.y + candidate.width > base_width + EPS:
            return False
        other_obstacles = _all_obstacles(others)
        for moving_box in candidate.obstacle_boxes():
            if any(
                _boxes_collide(moving_box, fixed_box, gap)
                for fixed_box in other_obstacles
            ):
                return False
        return (
            _placement_support_ratio(candidate, other_obstacles)
            >= minimum_support - EPS
        )

    for _ in range(max(1, int(max_passes))):
        moved_this_pass = 0
        order = sorted(
            range(len(working)),
            key=lambda index: (
                working[index].z,
                working[index].y,
                working[index].x,
                -working[index].part.area,
                working[index].part.name,
            ),
        )
        for index in order:
            placement = working[index]
            if (
                placement.part.category in excluded
                or id(placement.part) in excluded_ids
            ):
                continue
            others = working[:index] + working[index + 1 :]
            # 对齐锚点只取同一Z底面的板件。跨层边线会制造截图中的
            # 阶梯式错位；碰撞与支撑验证仍然使用全部三维障碍物。
            same_layer = [
                item for item in others if abs(item.z - placement.z) <= EPS
            ]
            other_envelopes = [envelope(item) for item in same_layer]

            # X/Y联合搜索是硬锚定规则：优先整体前左角，其次是整体
            # X=0或Y=0外边缘，再沿已经放好的板件外包络向内连续展开。
            # 这一步能解决单独沿X、Y移动时被L形障碍卡在内部的问题。
            x_joint = [0.0, placement.x]
            y_joint = [0.0, placement.y]
            x_joint.extend(box.right + gap for box in other_envelopes)
            y_joint.extend(box.back + gap for box in other_envelopes)
            x_joint = sorted(
                set(
                    round(value, 7)
                    for value in x_joint
                    if -EPS <= value <= placement.x + EPS
                    and value + placement.length <= base_length + EPS
                )
            )
            y_joint = sorted(
                set(
                    round(value, 7)
                    for value in y_joint
                    if -EPS <= value <= placement.y + EPS
                    and value + placement.width <= base_width + EPS
                )
            )
            # 优先检查最靠外的边线；同时保留当前位置作为必备兜底。
            if len(x_joint) > 24:
                x_joint = x_joint[:23] + [round(placement.x, 7)]
            if len(y_joint) > 24:
                y_joint = y_joint[:23] + [round(placement.y, 7)]
            joint_candidates = sorted(
                (
                    (
                        int(x > EPS) + int(y > EPS),
                        round(x + y, 7),
                        round(y, 7),
                        round(x, 7),
                    ),
                    x,
                    y,
                )
                for x in x_joint
                for y in y_joint
            )
            joint_best = None
            for _, x, y in joint_candidates:
                candidate = PlacedItem(
                    placement.part,
                    max(0.0, x),
                    max(0.0, y),
                    placement.z,
                    placement.rotated,
                    placement.virtual,
                )
                if valid_candidate(candidate, others):
                    joint_best = candidate
                    break
            if joint_best is not None and (
                joint_best.x < placement.x - EPS
                or joint_best.y < placement.y - EPS
            ):
                total_shift += (placement.x - joint_best.x) + (
                    placement.y - joint_best.y
                )
                working[index] = joint_best
                moved_parts.add(id(placement.part))
                moved_this_pass += 1
                continue

            # 先沿X向左压，再沿Y向前压；多轮后可以处理L形阻挡。
            x_values = [0.0, placement.x]
            x_values.extend(box.right + gap for box in other_envelopes)
            x_values = sorted(
                set(
                    round(value, 7)
                    for value in x_values
                    if -EPS <= value <= placement.x + EPS
                    and value + placement.length <= base_length + EPS
                )
            )
            best_x = placement.x
            for x in x_values:
                candidate = PlacedItem(
                    placement.part,
                    max(0.0, x),
                    placement.y,
                    placement.z,
                    placement.rotated,
                    placement.virtual,
                )
                if valid_candidate(candidate, others):
                    best_x = candidate.x
                    break
            if best_x < placement.x - EPS:
                total_shift += placement.x - best_x
                placement = PlacedItem(
                    placement.part,
                    best_x,
                    placement.y,
                    placement.z,
                    placement.rotated,
                    placement.virtual,
                )
                working[index] = placement
                moved_parts.add(id(placement.part))
                moved_this_pass += 1

            others = working[:index] + working[index + 1 :]
            same_layer = [
                item for item in others if abs(item.z - placement.z) <= EPS
            ]
            other_envelopes = [envelope(item) for item in same_layer]
            y_values = [0.0, placement.y]
            y_values.extend(box.back + gap for box in other_envelopes)
            y_values = sorted(
                set(
                    round(value, 7)
                    for value in y_values
                    if -EPS <= value <= placement.y + EPS
                    and value + placement.width <= base_width + EPS
                )
            )
            best_y = placement.y
            for y in y_values:
                candidate = PlacedItem(
                    placement.part,
                    placement.x,
                    max(0.0, y),
                    placement.z,
                    placement.rotated,
                    placement.virtual,
                )
                if valid_candidate(candidate, others):
                    best_y = candidate.y
                    break
            if best_y < placement.y - EPS:
                total_shift += placement.y - best_y
                working[index] = PlacedItem(
                    placement.part,
                    placement.x,
                    best_y,
                    placement.z,
                    placement.rotated,
                    placement.virtual,
                )
                moved_parts.add(id(placement.part))
                moved_this_pass += 1
        if moved_this_pass == 0:
            break

    return working, {
        "moved_count": len(moved_parts),
        "total_shift": total_shift,
    }


def build_pack(parts, settings):
    result = PackResult()
    if not parts:
        result.warnings.append("没有可包装的有效板件。")
        return result

    base, base_length, base_width, warnings = _choose_base_and_footprint(
        parts, settings.allow_rotate
    )
    result.base_length = base_length
    result.base_width = base_width
    result.warnings.extend(warnings)
    sparse_composites = _sparse_composite_parts(parts)
    if sparse_composites and getattr(settings, "preserve_groups", False):
        result.warnings.append(
            "检测到 %d 个低填充率 Group/Block；整体包装会形成明显悬空空腔。"
            "组合仍保持整体；请核对衬垫和承托，不应为提高利用率自动拆组。"
            % len(sparse_composites)
        )
    base.category = "base"
    regular, thin, special, rare_keys = _classify_parts(parts, base)
    if not settings.thin_last:
        regular.extend(thin)
        thin = []
    solver_trace = []
    deferred_fragments = []

    placements = [PlacedItem(base, 0.0, 0.0, 0.0, False)]
    current_height = base.height

    # 基板所在层只允许同厚度板件补位。
    base_layer = MaxRectsLayer(base_length, base_width, settings.gap)
    base_layer.occupy(0.0, 0.0, base.length, base.width)
    base_key = _thickness_key(base)
    same_as_base = [p for p in regular if abs(_thickness_key(p) - base_key) <= 0.2]
    regular = [p for p in regular if p not in same_as_base]
    added, leftover, _ = _pack_same_thickness_layers(
        same_as_base,
        base_length,
        base_width,
        current_height,
        settings.gap,
        settings.allow_rotate,
        existing_layer=base_layer,
        existing_z=0.0,
        trace=solver_trace,
        stage="base_same_thickness_fill",
    )
    placements.extend(added)
    regular.extend(leftover)

    # 小型常规板先暂存；大型板和组合组件形成规整主体后，再让这些
    # 小板尝试真实组件空腔，失败的才回到正常二维层。
    regular_cavity_pool = [
        part
        for part in regular
        if len(part.obstacles) == 1 and _is_strip_or_small(part, base.area)
    ]
    regular = [part for part in regular if part not in regular_cavity_pool]

    # 第一阶段：先排常规大板和组合组件。按厚度连续成层，大面积板组优先。
    groups = defaultdict(list)
    for part in regular:
        groups[_thickness_key(part)].append(part)
    ordered_groups = sorted(
        groups.values(),
        key=lambda group: (
            sum(p.area for p in group),
            len(group),
            max(p.area for p in group),
        ),
        reverse=True,
    )
    unpacked = []
    cavity_regular_count = 0
    for group in ordered_groups:
        group.sort(key=lambda p: (p.area, min(p.length, p.width)), reverse=True)
        simple_parts = [part for part in group if len(part.obstacles) == 1]
        composite_parts = [part for part in group if len(part.obstacles) != 1]
        gap_added, gap_left, gap_stats = _best_existing_volume_fill(
            simple_parts,
            placements,
            base_length,
            base_width,
            settings.gap,
            settings.allow_rotate,
            current_height,
        )
        placements.extend(gap_added)
        cavity_regular_count += gap_stats["cavity_count"]
        group = composite_parts + gap_left
        solver_trace.append(
            {
                "stage": "regular_existing_volume_%.1fmm"
                % _thickness_key((group or simple_parts)[0]),
                "candidate_count": gap_stats["candidate_count"],
                "placed_count": gap_stats["placed_count"],
                "remaining_count": len(group),
                "cavity_count": gap_stats["cavity_count"],
                "order": gap_stats.get("order", "none"),
            }
        )
        if not group:
            continue
        added, leftover, current_height = _pack_same_thickness_layers(
            group,
            base_length,
            base_width,
            current_height,
            settings.gap,
            settings.allow_rotate,
            trace=solver_trace,
            stage="regular_%.1fmm" % _thickness_key(group[0]),
            deferred_out=deferred_fragments,
            defer_sparse_tail=True,
        )
        placements.extend(added)
        unpacked.extend(leftover)

    regular_cavity_pool = sorted(
        regular_cavity_pool,
        key=lambda item: (item.area, min(item.length, item.width)),
        reverse=True,
    )
    cavity_added, regular_cavity_left, cavity_pool_stats = (
        _best_existing_volume_fill(
            regular_cavity_pool,
            placements,
            base_length,
            base_width,
            settings.gap,
            settings.allow_rotate,
            current_height,
            allow_composite_cavity=settings.special_gap_fill,
        )
    )
    placements.extend(cavity_added)
    cavity_regular_count += cavity_pool_stats["cavity_count"]
    solver_trace.append(
        {
            "stage": "regular_cavity_and_existing_volume",
            "candidate_count": cavity_pool_stats["candidate_count"],
            "placed_count": cavity_pool_stats["placed_count"],
            "remaining_count": len(regular_cavity_left),
            "cavity_count": cavity_pool_stats["cavity_count"],
            "order": cavity_pool_stats.get("order", "none"),
        }
    )

    # 未进入空腔的小型常规板仍然按同厚结构化行列摆放。
    cavity_left_groups = defaultdict(list)
    for part in regular_cavity_left:
        cavity_left_groups[_thickness_key(part)].append(part)
    ordered_cavity_left = sorted(
        cavity_left_groups.values(),
        key=lambda group: (
            sum(p.area for p in group),
            len(group),
            max(p.area for p in group),
        ),
        reverse=True,
    )
    for group in ordered_cavity_left:
        group.sort(key=lambda p: (p.area, min(p.length, p.width)), reverse=True)
        added, leftover, current_height = _pack_same_thickness_layers(
            group,
            base_length,
            base_width,
            current_height,
            settings.gap,
            settings.allow_rotate,
            trace=solver_trace,
            stage="regular_cavity_left_%.1fmm" % _thickness_key(group[0]),
            deferred_out=deferred_fragments,
            defer_sparse_tail=True,
        )
        placements.extend(added)
        unpacked.extend(leftover)

    # 常规板完成后先做一次内部回填，压缩出的低层空间留给后续板件。
    placements = _gravity_compress(
        placements, solid_envelope_categories=("thin_2_5",)
    )
    placements, regular_refill_stats = _refill_lower_3d_gaps(
        placements,
        base_length,
        base_width,
        settings.gap,
        settings.allow_rotate,
        excluded_categories=("thin_2_5",),
        top_layer_only=False,
        sparse_layers_only=True,
    )
    current_height = max([placement.top for placement in placements] or [0.0])

    # 特殊小板在生成二维层前先尝试组件空腔；2.5mm薄板明确排除。
    special_added, special_cavity_left, special_fill_stats = (
        _best_existing_volume_fill(
            special,
            placements,
            base_length,
            base_width,
            settings.gap,
            settings.allow_rotate,
            current_height,
            allow_composite_cavity=settings.special_gap_fill,
        )
    )
    placements.extend(special_added)
    cavity_special_count = special_fill_stats["cavity_count"]
    solver_trace.append(
        {
            "stage": "special_cavity_and_existing_volume",
            "candidate_count": special_fill_stats["candidate_count"],
            "placed_count": special_fill_stats["placed_count"],
            "remaining_count": len(special_cavity_left),
            "cavity_count": special_fill_stats["cavity_count"],
            "order": special_fill_stats.get("order", "none"),
        }
    )

    # 第二阶段：薄板和未进入空腔的特殊板按厚度分组。优先总面积大、
    # 数量多的组；同厚度连续摆放，避免层序杂乱。
    secondary_groups = defaultdict(list)
    for part in thin + special_cavity_left:
        secondary_groups[_thickness_key(part)].append(part)
    ordered_secondary = sorted(
        secondary_groups.values(),
        key=lambda group: (
            sum(p.area for p in group),
            len(group),
            max(p.area for p in group),
        ),
        reverse=True,
    )
    for group in ordered_secondary:
        group.sort(key=lambda p: (p.area, min(p.length, p.width)), reverse=True)
        added, leftover, current_height = _pack_same_thickness_layers(
            group,
            base_length,
            base_width,
            current_height,
            settings.gap,
            settings.allow_rotate,
            trace=solver_trace,
            stage="secondary_%.1fmm" % _thickness_key(group[0]),
            deferred_out=deferred_fragments,
            defer_sparse_tail=True,
        )
        placements.extend(added)
        unpacked.extend(leftover)

    # 第三阶段：此前会单独形成低利用率尾层的碎板，最后扫描全体已有
    # 3D 空隙；找不到时才建立紧凑的顶部混合层。
    deferred_left = []
    deferred_thin = []
    deferred_eligible = []
    for part in sorted(
        deferred_fragments,
        key=lambda item: (item.area, min(item.length, item.width)),
        reverse=True,
    ):
        if part.category == "thin_2_5":
            deferred_thin.append(part)
            continue
        deferred_eligible.append(part)
    deferred_added, deferred_left, deferred_fill_stats = (
        _best_existing_volume_fill(
            deferred_eligible,
            placements,
            base_length,
            base_width,
            settings.gap,
            settings.allow_rotate,
            current_height,
            allow_composite_cavity=settings.special_gap_fill,
        )
    )
    placements.extend(deferred_added)
    solver_trace.append(
        {
            "stage": "deferred_global_existing_volume",
            "candidate_count": deferred_fill_stats["candidate_count"],
            "placed_count": deferred_fill_stats["placed_count"],
            "remaining_count": len(deferred_left),
            "cavity_count": deferred_fill_stats["cavity_count"],
            "order": deferred_fill_stats.get("order", "none"),
        }
    )

    if deferred_left:
        added, leftover, current_height = _pack_fallback_top_layers(
            deferred_left,
            base_length,
            base_width,
            current_height,
            settings.gap,
            settings.allow_rotate,
            trace=solver_trace,
            stage="deferred_fragment_top_fallback",
        )
        placements.extend(added)
        unpacked.extend(leftover)

    # 2.5mm薄板不进入框架、组件等内部3D空腔；延期薄板只在整体顶部
    # 继续按二维同厚层从前左边缘排布。
    if deferred_thin:
        added, leftover, current_height = _pack_same_thickness_layers(
            deferred_thin,
            base_length,
            base_width,
            current_height,
            settings.gap,
            settings.allow_rotate,
            trace=solver_trace,
            stage="deferred_thin_top",
            defer_sparse_tail=False,
        )
        placements.extend(added)
        unpacked.extend(leftover)

    # 飞机盒最后加入，避免预留盒先抬高 current_height，迫使延期薄板
    # 叠到盒子上方。无=不建立；有=实物；预留=只占空间、不计利用率。
    hardware_count = 0
    hardware_mode = _hardware_mode(settings)
    if hardware_mode != "none":
        hardware = _make_virtual_hardware(settings)
        if _fits_footprint(hardware, base_length, base_width, True):
            hardware_placement = _find_3d_candidate(
                hardware,
                placements,
                base_length,
                base_width,
                settings.gap,
                True,
                current_height,
                only_existing_volume=True,
                prefer_rear_right=True,
            )
            if hardware_placement is None:
                hardware_placement = _find_3d_candidate(
                    hardware,
                    placements,
                    base_length,
                    base_width,
                    settings.gap,
                    True,
                    current_height,
                    only_existing_volume=False,
                    prefer_rear_right=True,
                )
            if hardware_placement is None:
                hardware_placement = PlacedItem(
                    hardware,
                    max(0.0, base_length - hardware.length),
                    max(0.0, base_width - hardware.width),
                    current_height,
                    False,
                    hardware_mode == "reserve",
                )
            hardware_placement.virtual = hardware_mode == "reserve"
            placements.append(hardware_placement)
            hardware_count = 1
            current_height = max(current_height, hardware_placement.top)
        else:
            result.warnings.append("五金飞机盒尺寸超过包装基准，已跳过。")

    # 最终优化顺序：安全落底 -> 低利用率层/组件空腔重排 ->
    # 全局低层回填 -> 同层边缘压紧。每一步都保持零碰撞且不增高。
    placements = _gravity_compress(
        placements, solid_envelope_categories=("thin_2_5",)
    )
    placements, cavity_relocation_stats = (
        _relocate_exposed_parts_to_composite_cavities(
            placements,
            base_length,
            base_width,
            settings.gap,
            settings.allow_rotate,
        )
    )
    placements = _gravity_compress(
        placements, solid_envelope_categories=("thin_2_5",)
    )
    placements, refill_stats = _refill_lower_3d_gaps(
        placements,
        base_length,
        base_width,
        settings.gap,
        settings.allow_rotate,
        excluded_categories=("thin_2_5",),
        top_layer_only=False,
        sparse_layers_only=True,
    )
    placements = _gravity_compress(
        placements, solid_envelope_categories=("thin_2_5",)
    )
    protected_cavity_ids = _composite_cavity_part_ids(placements)
    protected_cavity_ids.update(cavity_relocation_stats["moved_part_ids"])
    placements, edge_compaction_stats = _edge_compact_xy(
        placements,
        base_length,
        base_width,
        settings.gap,
        excluded_part_ids=protected_cavity_ids,
    )
    placements = _gravity_compress(
        placements, solid_envelope_categories=("thin_2_5",)
    )
    result.placements = placements
    support_review = []
    for placement in placements:
        if placement.virtual:
            continue
        obstacles = _all_obstacles([p for p in placements if p is not placement])
        ratio = _placement_support_ratio(placement, obstacles)
        if ratio < MIN_SUPPORT_RATIO - EPS:
            support_review.append({"part_id": str(placement.part.name), "support_ratio": ratio})
    if support_review:
        result.warnings.append("最终布局 %d 个包装单元支撑率低于 %.0f%%；组合未拆开。请工厂加衬垫/承托或调整包装，运输高度须复核。" % (len(support_review), MIN_SUPPORT_RATIO * 100))
    placement_tops = [placement.top for placement in placements]
    result.content_height = max(placement_tops) if placement_tops else 0.0
    if unpacked:
        result.warnings.append(
            "%d 个部件无法放入当前包装基准，未生成输出。" % len(unpacked)
        )
    packed_content = [p for p in placements if not p.virtual]
    occupied_volume = sum(p.part.volume for p in packed_content)
    package_volume = max(base_length * base_width * result.content_height, EPS)
    result.stats = {
        "part_count": len(parts),
        "packed_count": len(packed_content),
        "special_count": len(special),
        "thin_count": len(thin),
        "cavity_regular_count": cavity_regular_count,
        "cavity_special_count": cavity_special_count,
        "cavity_relocation_count": cavity_relocation_stats["moved_count"],
        "cavity_fill_count": (
            cavity_regular_count
            + cavity_special_count
            + cavity_relocation_stats["moved_count"]
        ),
        "hardware_count": hardware_count,
        "hardware_mode": hardware_mode,
        "deferred_fragment_count": len(deferred_fragments),
        "deferred_part_count": len(deferred_fragments),
        "deferred_layer_count": sum(
            item.get("deferred_layer_count", 0) for item in solver_trace
        ),
        "low_fill_layer_threshold": 0.60,
        "sparse_composite_count": len(sparse_composites),
        "rare_thickness_mm": sorted(rare_keys),
        "utilization": occupied_volume / package_volume,
        "solver": "global_sparse_layer_refill_edge_anchor_v8",
        "long_piece_short_axis_first": True,
        "edge_first": True,
        "structured_rows": True,
        "refill_top_layer_only": False,
        "refill_sparse_layers_only": True,
        "thin_internal_refill": False,
        "minimum_support_ratio": MIN_SUPPORT_RATIO,
        "support_review": support_review,
        "edge_compaction": {
            "moved_count": edge_compaction_stats["moved_count"],
            "total_shift_mm": round(
                _model_to_mm(edge_compaction_stats["total_shift"]), 3
            ),
        },
        "cavity_relocation": {
            "moved_count": cavity_relocation_stats["moved_count"],
            "height_before_mm": round(
                _model_to_mm(cavity_relocation_stats["height_before"]), 3
            ),
            "height_after_mm": round(
                _model_to_mm(cavity_relocation_stats["height_after"]), 3
            ),
            "height_saved_mm": round(
                _model_to_mm(cavity_relocation_stats["height_saved"]), 3
            ),
        },
        "regular_refill": {
            "moved_count": regular_refill_stats["moved_count"],
            "height_before_mm": round(
                _model_to_mm(regular_refill_stats["height_before"]), 3
            ),
            "height_after_mm": round(
                _model_to_mm(regular_refill_stats["height_after"]), 3
            ),
            "height_saved_mm": round(
                _model_to_mm(regular_refill_stats["height_saved"]), 3
            ),
        },
        "lower_gap_refill": {
            "moved_count": refill_stats["moved_count"],
            "height_before_mm": round(
                _model_to_mm(refill_stats["height_before"]), 3
            ),
            "height_after_mm": round(
                _model_to_mm(refill_stats["height_after"]), 3
            ),
            "height_saved_mm": round(
                _model_to_mm(refill_stats["height_saved"]), 3
            ),
        },
        "solver_candidates": sum(
            item.get("candidate_count", 0) for item in solver_trace
        ),
        "solver_trace": solver_trace,
    }
    return result


def _ensure_layer(name, color):
    index = sc.doc.Layers.FindByFullPath(name, -1)
    if index >= 0:
        layer = sc.doc.Layers[index]
        if layer is not None and layer.IsDeleted:
            layer.IsDeleted = False
            sc.doc.Layers.Modify(layer, index, True)
        return index
    layer = rd.Layer()
    layer.Name = name
    layer.Color = color
    return sc.doc.Layers.Add(layer)


def _prepare_layers(clear_previous):
    # Eto Color 转 System.Drawing.Color 在不同 Rhino 版本不稳定，改用 Rhino 内置颜色。
    import System.Drawing

    colors = {
        LAYER_STACK: System.Drawing.Color.FromArgb(71, 112, 142),
        LAYER_BOX: System.Drawing.Color.FromArgb(50, 65, 70),
        LAYER_LABEL: System.Drawing.Color.FromArgb(150, 45, 45),
        LAYER_HARDWARE: System.Drawing.Color.FromArgb(220, 125, 35),
    }
    indices = {}
    for name in OUTPUT_LAYERS:
        indices[name] = _ensure_layer(name, colors[name])
    if clear_previous:
        for layer_index in indices.values():
            layer = sc.doc.Layers[layer_index]
            objects = sc.doc.Objects.FindByLayer(layer)
            if objects:
                for obj in objects:
                    sc.doc.Objects.Delete(obj.Id, True)
    return indices


def _selection_bbox(object_ids):
    bbox = rg.BoundingBox.Empty
    found = False
    for object_id in object_ids:
        obj = sc.doc.Objects.FindId(object_id)
        if obj is None:
            continue
        current = obj.Geometry.GetBoundingBox(True)
        if not current.IsValid:
            continue
        if not found:
            bbox = current
            found = True
        else:
            bbox.Union(current)
    return bbox if found else rg.BoundingBox.Unset


def _choose_output_origin(settings, object_ids, package_length):
    if settings.output_mode == 1:
        return rg.Point3d.Origin
    if settings.output_mode == 2:
        point = rs.GetPoint("指定包装结果左前下角位置")
        if point is None:
            return None
        return rg.Point3d(point)
    bbox = _selection_bbox(object_ids)
    if not bbox.IsValid:
        return rg.Point3d.Origin
    separation = max(_mm_to_model(500.0), package_length * 0.08)
    return rg.Point3d(bbox.Max.X + separation, bbox.Min.Y, bbox.Min.Z)


def _placement_transform(placement, origin):
    transform = rg.Transform.Identity
    if placement.rotated:
        rotation = rg.Transform.Rotation(
            math.pi * 0.5, rg.Vector3d.ZAxis, rg.Point3d.Origin
        )
        normalize = rg.Transform.Translation(placement.part.width, 0.0, 0.0)
        transform = normalize * rotation
    translation = rg.Transform.Translation(
        origin.X + placement.x,
        origin.Y + placement.y,
        origin.Z + placement.z,
    )
    return translation * transform


def _attributes(layer_index, name):
    attributes = rd.ObjectAttributes()
    attributes.LayerIndex = int(layer_index)
    attributes.Name = str(name)
    attributes.SetUserString("RPO.Version", PLUGIN_VERSION)
    return attributes


def _add_real_placement(placement, origin, layer_index, sequence):
    added = []
    transform = _placement_transform(placement, origin)
    try:
        for geometry in placement.part.geometries:
            duplicate = _duplicate_geometry(geometry)
            if duplicate is None or not duplicate.Transform(transform):
                raise ValueError("包装单元几何复制失败：%s" % placement.part.name)
            attributes = _attributes(
                layer_index, "RPO_%03d_%s" % (sequence, placement.part.name)
            )
            attributes.SetUserString("RPO.Category", placement.part.category)
            attributes.SetUserString("RPO.Rotated90", str(placement.rotated))
            object_id = sc.doc.Objects.Add(duplicate, attributes)
            if object_id == System.Guid.Empty:
                raise ValueError("包装单元输出失败：%s" % placement.part.name)
            added.append(object_id)
    except Exception:
        for object_id in added:
            sc.doc.Objects.Delete(object_id, True)
        raise
    return added


def _box_brep(length, width, height, origin):
    plane = rg.Plane(origin, rg.Vector3d.XAxis, rg.Vector3d.YAxis)
    box = rg.Box(
        plane,
        rg.Interval(0.0, length),
        rg.Interval(0.0, width),
        rg.Interval(0.0, height),
    )
    return box.ToBrep()


def _add_hardware(placement, origin, layer_index):
    local = rg.Point3d(
        origin.X + placement.x, origin.Y + placement.y, origin.Z + placement.z
    )
    brep = _box_brep(placement.length, placement.width, placement.height, local)
    name = "RPO_五金飞机盒预留" if placement.virtual else "RPO_五金飞机盒"
    attributes = _attributes(layer_index, name)
    attributes.SetUserString(
        "RPO.VirtualReservation", "True" if placement.virtual else "False"
    )
    attributes.SetUserString(
        "RPO.HardwareMode", "reserve" if placement.virtual else "included"
    )
    return sc.doc.Objects.AddBrep(brep, attributes)


def _add_box_edges(length, width, height, origin, layer_index, name):
    x, y, z = origin.X, origin.Y, origin.Z
    points = [
        rg.Point3d(x, y, z),
        rg.Point3d(x + length, y, z),
        rg.Point3d(x + length, y + width, z),
        rg.Point3d(x, y + width, z),
        rg.Point3d(x, y, z + height),
        rg.Point3d(x + length, y, z + height),
        rg.Point3d(x + length, y + width, z + height),
        rg.Point3d(x, y + width, z + height),
    ]
    edges = [
        (0, 1),
        (1, 2),
        (2, 3),
        (3, 0),
        (4, 5),
        (5, 6),
        (6, 7),
        (7, 4),
        (0, 4),
        (1, 5),
        (2, 6),
        (3, 7),
    ]
    added = []
    for start, end in edges:
        attributes = _attributes(layer_index, name)
        object_id = sc.doc.Objects.AddLine(points[start], points[end], attributes)
        if object_id != System.Guid.Empty:
            added.append(object_id)
    return added


def _add_model_text(text, point, height, layer_index, name):
    """添加真正的 Rhino 多行文字，而不是始终朝向镜头的彩色 TextDot。"""
    entity = rg.TextEntity()
    entity.Plane = rg.Plane(
        point, rg.Vector3d.XAxis, rg.Vector3d.YAxis
    )
    entity.PlainText = str(text)
    entity.TextHeight = max(float(height), _mm_to_model(1.0))
    try:
        entity.Justification = rg.TextJustification.BottomLeft
    except Exception:
        pass
    attributes = _attributes(layer_index, name)
    return sc.doc.Objects.AddText(entity, attributes)


def _result_dimensions(result, settings):
    margin = settings.outer_margin
    package_l = result.base_length + 2.0 * margin
    package_w = result.base_width + 2.0 * margin
    package_h = result.content_height + 2.0 * margin
    final_l = package_l + _mm_to_model(120.0)
    final_w = package_w + _mm_to_model(85.0)
    final_h = package_h + _mm_to_model(40.0)
    girth_mm = _model_to_mm(final_l + 2.0 * (final_w + final_h))
    return {
        "content_l": result.base_length,
        "content_w": result.base_width,
        "content_h": result.content_height,
        "package_l": package_l,
        "package_w": package_w,
        "package_h": package_h,
        "final_l": final_l,
        "final_w": final_w,
        "final_h": final_h,
        "girth_cm": girth_mm / 10.0,
    }


def output_pack(result, settings, object_ids):
    import System

    layers = _prepare_layers(settings.clear_previous)
    origin = _choose_output_origin(settings, object_ids, result.base_length)
    if origin is None:
        return None
    created = []
    run_token = str(System.Guid.NewGuid())[:8]

    for sequence, placement in enumerate(result.placements, 1):
        if placement.part.category == "hardware":
            object_id = _add_hardware(
                placement, origin, layers[LAYER_HARDWARE]
            )
            if object_id != System.Guid.Empty:
                created.append(object_id)
        else:
            unit_ids = []
            try:
                unit_ids = _add_real_placement(
                    placement, origin, layers[LAYER_STACK], sequence
                )
                # 一个包装单元的所有几何必须进入同一个 Rhino Group。
                if len(unit_ids) > 1:
                    group_name = "RPO_UNIT_%s_%03d" % (run_token, sequence)
                    if not rs.AddGroup(group_name):
                        raise ValueError("无法建立包装组合：%s" % placement.part.name)
                    rs.AddObjectsToGroup(unit_ids, group_name)
                    members = set(str(item) for item in (rs.ObjectsByGroup(group_name) or []))
                    if members != set(str(item) for item in unit_ids):
                        raise ValueError("包装组合成员不完整：%s" % placement.part.name)
                created.extend(unit_ids)
            except Exception:
                for object_id in created + unit_ids:
                    sc.doc.Objects.Delete(object_id, True)
                raise
        if settings.show_labels:
            center = rg.Point3d(
                origin.X + placement.x + placement.length * 0.5,
                origin.Y + placement.y + placement.width * 0.5,
                origin.Z + placement.z + placement.height,
            )
            # 手动开启时只显示稳定的三位编号，不把源模型长名称铺满视图。
            label = "%03d" % sequence
            object_id = _add_model_text(
                label,
                center,
                _mm_to_model(22.0),
                layers[LAYER_LABEL],
                "RPO_部件标签",
            )
            if object_id != System.Guid.Empty:
                created.append(object_id)

    dimensions = _result_dimensions(result, settings)
    if settings.draw_package_box:
        margin = settings.outer_margin
        box_origin = rg.Point3d(
            origin.X - margin, origin.Y - margin, origin.Z - margin
        )
        created.extend(
            _add_box_edges(
                dimensions["package_l"],
                dimensions["package_w"],
                dimensions["package_h"],
                box_origin,
                layers[LAYER_BOX],
                "RPO_包装外框",
            )
        )

    info = (
        "内容：%s × %s × %s mm\n"
        "外框：%s × %s × %s mm\n"
        "运输：%s × %s × %s mm\n"
        "围长：%.1f cm\n"
        "空间利用率：%.1f%%"
        % (
            _format_mm(dimensions["content_l"]),
            _format_mm(dimensions["content_w"]),
            _format_mm(dimensions["content_h"]),
            _format_mm(dimensions["package_l"]),
            _format_mm(dimensions["package_w"]),
            _format_mm(dimensions["package_h"]),
            _format_mm(dimensions["final_l"]),
            _format_mm(dimensions["final_w"]),
            _format_mm(dimensions["final_h"]),
            dimensions["girth_cm"],
            result.stats.get("utilization", 0.0) * 100.0,
        )
    )
    text_point = rg.Point3d(
        origin.X + dimensions["package_l"] + _mm_to_model(120.0),
        origin.Y,
        origin.Z,
    )
    text_id = _add_model_text(
        info,
        text_point,
        _mm_to_model(28.0),
        layers[LAYER_LABEL],
        "RPO_包装尺寸",
    )
    if text_id != System.Guid.Empty:
        created.append(text_id)

    report = {
        "plugin": PLUGIN_NAME,
        "version": PLUGIN_VERSION,
        "document_units": str(sc.doc.ModelUnitSystem),
        "content_mm": {
            "length": round(_model_to_mm(dimensions["content_l"]), 3),
            "width": round(_model_to_mm(dimensions["content_w"]), 3),
            "height": round(_model_to_mm(dimensions["content_h"]), 3),
        },
        "package_mm": {
            "length": round(_model_to_mm(dimensions["package_l"]), 3),
            "width": round(_model_to_mm(dimensions["package_w"]), 3),
            "height": round(_model_to_mm(dimensions["package_h"]), 3),
        },
        "shipping_mm": {
            "length": round(_model_to_mm(dimensions["final_l"]), 3),
            "width": round(_model_to_mm(dimensions["final_w"]), 3),
            "height": round(_model_to_mm(dimensions["final_h"]), 3),
        },
        "girth_cm": round(dimensions["girth_cm"], 3),
        "stats": result.stats,
        "warnings": result.warnings,
        "created_object_count": len(created),
    }
    sc.doc.Strings.SetString(
        "RhinoPackOptimizer.LastResult",
        json.dumps(report, ensure_ascii=False, indent=2),
    )
    sc.doc.Views.Redraw()
    return report


class SettingsDialog(forms.Dialog):
    def __init__(self, settings):
        forms.Dialog.__init__(self)
        self.settings = settings
        self.result_ok = False
        self.Title = "Rhino 家具包装优化器 1.6.1"
        self.Padding = drawing.Padding(14)
        self.Resizable = True
        self.ClientSize = drawing.Size(860, 500)

        self.hardware_l = _new_textbox(settings.hardware_length_mm)
        self.hardware_w = _new_textbox(settings.hardware_width_mm)
        self.hardware_h = _new_textbox(settings.hardware_height_mm)

        self.hardware_mode = forms.DropDown()
        self.hardware_mode.Items.Add("无（不加入包装）")
        self.hardware_mode.Items.Add("有（计入包装内容）")
        self.hardware_mode.Items.Add("预留（只占空间）")
        mode_index = {"none": 0, "included": 1, "reserve": 2}
        self.hardware_mode.SelectedIndex = mode_index.get(
            getattr(settings, "hardware_mode", "reserve"), 2
        )
        self.hardware_mode.SelectedIndexChanged += self._on_hardware_mode_changed

        self.hardware_l_label = _new_label("飞机盒长度（mm）")
        self.hardware_w_label = _new_label("飞机盒宽度（mm）")
        self.hardware_h_label = _new_label("飞机盒高度（mm）")

        self.allow_rotate = _new_checkbox(
            "允许板件正交 90° 旋转", settings.allow_rotate
        )
        self.special_fill = _new_checkbox(
            "特殊厚度小板 / 条子最后扫描 3D 空隙", settings.special_gap_fill
        )
        self.thin_last = _new_checkbox(
            "2.5mm 薄板集中后置", settings.thin_last
        )
        self.draw_box = _new_checkbox(
            "生成包装外框", settings.draw_package_box
        )
        self.show_labels = _new_checkbox(
            "显示简短部件编号（001、002…）", settings.show_labels
        )
        self.clear_previous = _new_checkbox(
            "运行前清理上一次 RPO 输出", settings.clear_previous
        )

        self.output_mode = forms.DropDown()
        self.output_mode.Items.Add("原模型右侧（推荐）")
        self.output_mode.Items.Add("世界原点")
        self.output_mode.Items.Add("运行后指定点")
        self.output_mode.SelectedIndex = settings.output_mode

        left = forms.DynamicLayout()
        left.Spacing = drawing.Size(8, 8)
        left.AddRow(_new_label("输出位置"), self.output_mode)
        left.AddRow(None)
        left.AddRow(_new_label("Group / Block 固定作为整体包装单元"))
        left.AddRow(self.allow_rotate)
        left.AddRow(self.special_fill)
        left.AddRow(self.thin_last)

        right = forms.DynamicLayout()
        right.Spacing = drawing.Size(8, 8)
        right.AddRow(_new_label("飞机盒处理"), self.hardware_mode)
        right.AddRow(self.hardware_l_label, self.hardware_l)
        right.AddRow(self.hardware_w_label, self.hardware_w)
        right.AddRow(self.hardware_h_label, self.hardware_h)
        right.AddRow(None)
        right.AddRow(self.draw_box)
        right.AddRow(self.show_labels)
        right.AddRow(self.clear_previous)

        note = _new_label(
            "常规板边缘起排 → 低于60%整层回滚 → 全局空位/组件空腔回填 → 同层压紧；薄板不进空腔"
        )
        note.TextColor = drawing.Colors.DimGray

        start = _new_button("开始计算")
        cancel = _new_button("取消")
        start.Click += self._on_start
        cancel.Click += self._on_cancel
        self.DefaultButton = start
        self.AbortButton = cancel

        root = forms.DynamicLayout()
        root.Spacing = drawing.Size(28, 10)
        # Rhino 8 CPython 的 Eto 绑定不能把 DynamicLayout 隐式转换为
        # TableRow/TableCell；直接交给 DynamicLayout.AddRow 才能稳定解析为 Control。
        root.AddRow(left, right)
        root.AddRow(None)
        root.AddRow(note)
        root.AddRow(None)
        root.AddRow(None, start, cancel)
        self.Content = root
        self._update_hardware_fields()

    def _on_hardware_mode_changed(self, sender, event):
        self._update_hardware_fields()

    def _update_hardware_fields(self):
        visible = int(self.hardware_mode.SelectedIndex) != 0
        for control in (
            self.hardware_l_label,
            self.hardware_l,
            self.hardware_w_label,
            self.hardware_w,
            self.hardware_h_label,
            self.hardware_h,
        ):
            control.Visible = visible

    def _on_start(self, sender, event):
        try:
            self.settings.gap_mm = 0.0
            self.settings.outer_margin_mm = 0.0
            mode_map = {0: "none", 1: "included", 2: "reserve"}
            self.settings.hardware_mode = mode_map.get(
                int(self.hardware_mode.SelectedIndex), "reserve"
            )
            self.settings.reserve_hardware = self.settings.hardware_mode != "none"
            if self.settings.hardware_mode == "none":
                self.settings.hardware_length_mm = 0.0
                self.settings.hardware_width_mm = 0.0
                self.settings.hardware_height_mm = 0.0
            else:
                self.settings.hardware_length_mm = _float_or_raise(
                    self.hardware_l.Text, "飞机盒长度", 1.0
                )
                self.settings.hardware_width_mm = _float_or_raise(
                    self.hardware_w.Text, "飞机盒宽度", 1.0
                )
                self.settings.hardware_height_mm = _float_or_raise(
                    self.hardware_h.Text, "飞机盒高度", 1.0
                )
            self.settings.preserve_groups = True
            self.settings.allow_rotate = bool(self.allow_rotate.Checked)
            self.settings.special_gap_fill = bool(self.special_fill.Checked)
            self.settings.thin_last = bool(self.thin_last.Checked)
            self.settings.draw_package_box = bool(self.draw_box.Checked)
            self.settings.show_labels = bool(self.show_labels.Checked)
            self.settings.clear_previous = bool(self.clear_previous.Checked)
            self.settings.output_mode = max(0, int(self.output_mode.SelectedIndex))
        except ValueError as error:
            forms.MessageBox.Show(self, str(error), "参数错误")
            return
        self.result_ok = True
        self.Close()

    def _on_cancel(self, sender, event):
        self.result_ok = False
        self.Close()


def _show_settings(settings):
    dialog = SettingsDialog(settings)
    dialog.ShowModal(Rhino.UI.RhinoEtoApp.MainWindow)
    return dialog.result_ok


def _completion_message(report):
    lines = [
        "包装优化完成。",
        "",
        "内容尺寸：{length:.1f} × {width:.1f} × {height:.1f} mm".format(
            **report["content_mm"]
        ),
        "包装外框：{length:.1f} × {width:.1f} × {height:.1f} mm".format(
            **report["package_mm"]
        ),
        "运输尺寸：{length:.1f} × {width:.1f} × {height:.1f} mm".format(
            **report["shipping_mm"]
        ),
        "围长：%.1f cm" % report["girth_cm"],
        "空间利用率：%.1f%%" % (report["stats"].get("utilization", 0.0) * 100.0),
        "已比较排布候选：%d 组" % report["stats"].get("solver_candidates", 0),
    ]
    refill = report["stats"].get("lower_gap_refill", {})
    if refill.get("moved_count", 0):
        lines.append(
            "低层空位回填：%d 件，减少高度 %.1f mm"
            % (refill["moved_count"], refill.get("height_saved_mm", 0.0))
        )
    lines.append("生成对象：%d" % report["created_object_count"])
    if report["warnings"]:
        lines.extend(["", "提示："] + ["- " + item for item in report["warnings"]])
    return "\n".join(lines)


def _assert_complete_pack(parts, result):
    """不允许用缺件或重复件的排布生成看似完整的包装副本。"""
    expected = set(id(part) for part in parts)
    placed = [id(item.part) for item in result.placements if id(item.part) in expected]
    if len(placed) != len(expected) or set(placed) != expected:
        raise ValueError("包装结果存在缺件或重复件，已停止输出；请检查组合尺寸。")


def main(object_ids=None, settings=None, show_result=True, raise_errors=False):
    if settings is None:
        settings = Settings()
        if not _show_settings(settings):
            return

    if object_ids is None:
        object_ids = rs.GetObjects(
            "框选需要包装的板件 / Group / Block（源模型不会被修改）",
            preselect=True,
            select=False,
        )
    if not object_ids:
        return
    object_ids = list(object_ids)

    rs.EnableRedraw(False)
    try:
        selected_count = len(object_ids)
        object_ids = expand_group_selection(object_ids)
        parts = collect_parts(object_ids, True)
        if not parts:
            raise ValueError("选中对象中没有可处理的 Brep、Extrusion、Mesh 或 Block 几何。")

        valid_parts = []
        failed_names = []
        for index, part in enumerate(parts):
            Rhino.RhinoApp.SetCommandPrompt(
                "正在标准轴放平 %d / %d：%s" % (index + 1, len(parts), part.name)
            )
            if standardize_part(part):
                valid_parts.append(part)
            else:
                failed_names.append(part.name)
        if failed_names:
            raise ValueError(
                "有 %d 个包装单元无法识别三维包络，已停止输出：%s"
                % (len(failed_names), "、".join(failed_names[:5]))
            )
        if not valid_parts:
            raise ValueError("所有选中对象都无法识别出有效三维包络。")

        Rhino.RhinoApp.SetCommandPrompt("正在计算家具包装堆叠方案……")
        result = build_pack(valid_parts, settings)
        _assert_complete_pack(valid_parts, result)
        if len(object_ids) > selected_count:
            result.warnings.append(
                "已自动补齐 Group 中未直接选中的 %d 个成员。"
                % (len(object_ids) - selected_count)
            )

        Rhino.RhinoApp.SetCommandPrompt("正在生成独立包装副本……")
        report = output_pack(result, settings, object_ids)
        if report is None:
            return
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if show_result:
            rs.MessageBox(_completion_message(report), 0, "Rhino 家具包装优化器")
        return report
    except Exception as error:
        details = traceback.format_exc()
        print(details)
        if raise_errors:
            raise
        rs.MessageBox(
            "运行失败：%s\n\n详细错误已输出到 Rhino Python / 命令历史窗口。"
            % str(error),
            0,
            "Rhino 家具包装优化器",
        )
    finally:
        rs.EnableRedraw(True)
        sc.doc.Views.Redraw()
        Rhino.RhinoApp.SetCommandPrompt("")


if __name__ == "__main__":
    main()
