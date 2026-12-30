#!/usr/bin/env python3
# coding=utf-8
"""
offset_series.py -- Inkscape 1.x extension.

Duplicates each selected path N times and offsets copy n by n * step,
inward, outward, or both. Two interchangeable offset engines:

  lpe      Attaches Inkscape's own Offset live path effect to each copy.
           Zero external dependencies, non-destructive, re-editable.

  clipper  Flattens beziers to polylines and offsets them with pyclipper
           (Clipper). Emits plain static path data.

License: GPL-2.0-or-later
"""

import copy
import math

import inkex
from inkex import Group, PathElement, bezier

# Clipper is an integer-coordinate library. Multiply user units up by this
# before offsetting and divide back down afterwards.
CLIPPER_SCALE = 1000.0

# Attribute names we have to touch by hand.
NS_PATH_EFFECT = inkex.addNS("path-effect", "inkscape")
NS_ORIGINAL_D = inkex.addNS("original-d", "inkscape")

# Stars, polygons, arcs and spirals are rebuilt by Inkscape from these, which
# silently overrides `d`. They have to come off the copies.
SHAPE_PARAMS = [
    inkex.addNS(name, "sodipodi")
    for name in (
        "type", "sides", "cx", "cy", "r1", "r2", "arg1", "arg2", "rx", "ry",
        "start", "end", "open", "arc-type", "radius", "revolution",
        "expansion", "t0", "argument",
    )
] + [
    inkex.addNS(name, "inkscape")
    for name in ("flatsided", "rounded", "randomized")
]


class OffsetSeries(inkex.EffectExtension):
    """Generate a series of evenly spaced offsets from each selected path."""

    # ------------------------------------------------------------- arguments

    def add_arguments(self, pars):
        pars.add_argument("--tab")
        pars.add_argument("--count", type=int, default=5)
        pars.add_argument("--step", type=float, default=2.0)
        pars.add_argument("--unit", default="mm")
        pars.add_argument("--direction", default="inward")
        pars.add_argument("--join", default="miter")
        pars.add_argument("--miterlimit", type=float, default=4.0)
        pars.add_argument("--method", default="lpe")
        pars.add_argument("--flatness", type=float, default=0.25)
        pars.add_argument("--group", type=inkex.Boolean, default=True)
        pars.add_argument("--keep_original", type=inkex.Boolean, default=True)
        pars.add_argument("--fade", type=inkex.Boolean, default=False)

    # ------------------------------------------------------------------ main

    def effect(self):
        shapes = self.selected_shapes()
        if not shapes:
            raise inkex.AbortExtension("Select at least one path or shape.")
        if self.options.count < 1:
            raise inkex.AbortExtension("Number of copies must be at least 1.")
        if self.options.step <= 0:
            raise inkex.AbortExtension("Step distance must be greater than zero.")

        self.clipper = self.load_pyclipper() if self.options.method == "clipper" else None

        distances = self.build_distances()

        for elem in shapes:
            # A detached path twin of the source. Carries the same transform,
            # style and geometry, so offsets land in the right place, but the
            # user's original object is never modified.
            template = elem if isinstance(elem, PathElement) else elem.to_path_element()
            scale = self.composed_scale(elem)
            container = self.make_container(elem)

            made = 0
            for index, dist in enumerate(distances):
                if self.options.method == "clipper":
                    new = self.offset_via_clipper(template, dist, scale,
                                                  self.fill_rule(elem))
                else:
                    new = self.offset_via_lpe(template, dist)
                if new is None:
                    continue
                if self.options.fade:
                    self.apply_fade(new, index, len(distances))
                container.append(new)
                made += 1

            if made == 0:
                inkex.errormsg(
                    "No offsets produced for {}; the shape may be smaller "
                    "than the total inset distance.".format(elem.get_id())
                )
                if self.options.group:
                    container.delete()
            elif not self.options.keep_original:
                elem.delete()

    # ------------------------------------------------------------- selection

    def selected_shapes(self):
        """Return selected drawable elements, tolerating older inkex APIs."""
        try:
            selection = list(self.svg.selection.values())
        except AttributeError:  # inkex < 1.1
            selection = list(self.svg.selected.values())
        return [e for e in selection if isinstance(e, inkex.ShapeElement)]

    def make_container(self, elem):
        """Return the element the new copies should be appended to."""
        parent = elem.getparent()
        if not self.options.group:
            return parent
        group = Group()
        group.set_id(self.svg.get_unique_id("offsetseries"))
        group.label = "Offset series"
        parent.insert(parent.index(elem) + 1, group)
        return group

    # -------------------------------------------------------------- geometry

    def build_distances(self):
        """Signed offset distances, in the user-chosen unit."""
        steps = [self.options.step * n for n in range(1, self.options.count + 1)]
        if self.options.direction == "inward":
            return [-s for s in steps]
        if self.options.direction == "outward":
            return list(steps)
        return [-s for s in steps] + list(steps)

    def composed_scale(self, elem):
        """Average linear scale factor of an element's cumulative transform."""
        try:
            (a, c, _), (b, d, _) = elem.composed_transform().matrix
        except Exception:
            return 1.0
        sx = math.hypot(a, b)
        sy = math.hypot(c, d)
        avg = (sx + sy) / 2.0
        return avg if avg > 1e-9 else 1.0

    def to_user_units(self, dist):
        """Convert a signed distance in the chosen unit to SVG user units."""
        magnitude = self.svg.unittouu("{}{}".format(abs(dist), self.options.unit))
        return math.copysign(magnitude, dist)

    @staticmethod
    def source_d(elem):
        """Geometry as drawn: `d` holds the result of any live path effect."""
        return elem.get("d") or elem.get(NS_ORIGINAL_D)

    def fresh_copy(self, template):
        """A deep copy of the template with its identity and any LPE stripped."""
        new = copy.deepcopy(template)
        new.set_id(self.svg.get_unique_id("offset"))
        new.attrib.pop(NS_PATH_EFFECT, None)
        new.attrib.pop(NS_ORIGINAL_D, None)
        for key in SHAPE_PARAMS:
            new.attrib.pop(key, None)
        return new

    def apply_fade(self, elem, index, total):
        opacity = 1.0 - (index + 1) / float(total + 1)
        style = elem.style
        style["opacity"] = "{:.3f}".format(max(opacity, 0.05))
        elem.style = style

    # ------------------------------------------------------------ LPE engine

    def offset_via_lpe(self, template, dist):
        """Copy the path and hang an Offset live path effect off it."""
        geometry = self.source_d(template)
        if not geometry:
            return None
        new = self.fresh_copy(template)
        lpe = self.make_lpe(dist)
        new.set(NS_ORIGINAL_D, geometry)
        # Placeholder rendering until Inkscape evaluates the effect.
        new.set("d", geometry)
        new.set(NS_PATH_EFFECT, "#" + lpe.get("id"))
        return new

    def make_lpe(self, dist):
        """Create an <inkscape:path-effect effect="offset"> node in <defs>."""
        attrs = {
            "effect": "offset",
            "id": self.svg.get_unique_id("path-effect-offset"),
            "is_visible": "true",
            "lpeversion": "1.2",
            "linejoin_type": self.options.join,
            "miter_limit": "{:.6g}".format(self.options.miterlimit),
            "unit": self.options.unit,
            "offset": "{:.6g}".format(dist),
            "attempt_force_join": "false",
            "update_on_knot_move": "true",
        }
        try:
            lpe = inkex.PathEffect()
        except AttributeError:  # very old inkex without a PathEffect class
            lpe = inkex.etree.SubElement(
                self.svg.defs, inkex.addNS("path-effect", "inkscape")
            )
        for key, value in attrs.items():
            lpe.set(key, value)
        if lpe.getparent() is None:
            self.svg.defs.append(lpe)
        return lpe

    # -------------------------------------------------------- Clipper engine

    @staticmethod
    def load_pyclipper():
        try:
            import pyclipper  # noqa: PLC0415
        except ImportError:
            raise inkex.AbortExtension(
                "The 'Flatten now' engine needs the pyclipper module.\n\n"
                "Install it into the Python that Inkscape uses, e.g.\n"
                "    python3 -m pip install --user pyclipper\n\n"
                "Or switch the engine to 'Live path effect', which has no "
                "dependencies."
            )
        return pyclipper

    @staticmethod
    def fill_rule(elem):
        """Rule deciding which subpaths are holes. Unfilled outlines have no
        visible rule, so treat a nested contour as a hole."""
        style = elem.specified_style()
        if str(style.get("fill")) == "none":
            return "evenodd"
        return str(style.get("fill-rule") or "nonzero")

    def normalise(self, polygons, rule):
        """Union closed polygons so outers and holes wind oppositely."""
        pc = self.clipper
        polygons = [p for p in polygons if len(p) >= 3]
        if not polygons:
            return []
        fill = pc.PFT_EVENODD if rule == "evenodd" else pc.PFT_NONZERO
        union = pc.Pyclipper()
        try:
            union.AddPaths(polygons, pc.PT_SUBJECT, True)
        except pc.ClipperException:  # every polygon is degenerate
            return []
        return union.Execute(pc.CT_UNION, fill, fill)

    def offset_via_clipper(self, template, dist, scale, rule):
        """Flatten the path, offset the polygons, rebuild a static path."""
        pc = self.clipper
        subject, closed = self.flatten(template)
        if closed:
            subject = self.normalise(subject, rule)
        if not subject:
            return None

        # Offsets are computed in the element's own coordinate system, so undo
        # whatever scaling its ancestors apply.
        local = self.to_user_units(dist) / scale

        pco = pc.PyclipperOffset()
        pco.MiterLimit = self.options.miterlimit
        join = {
            "miter": pc.JT_MITER,
            "round": pc.JT_ROUND,
            "bevel": pc.JT_SQUARE,
        }[self.options.join]
        end = pc.ET_CLOSEDPOLYGON if closed else pc.ET_OPENROUND
        pco.AddPaths(subject, join, end)

        solution = pco.Execute(local * CLIPPER_SCALE)
        if not solution:
            return None

        new = self.fresh_copy(template)
        new.set("d", self.polygons_to_d(solution))
        return new

    def flatten(self, elem):
        """Return (integer polygons, is_closed) for an element's geometry."""
        geometry = self.source_d(elem)
        if not geometry:
            return [], False

        path = inkex.Path(geometry).to_absolute()
        csp = path.to_superpath()
        bezier.cspsubdiv(csp, self.options.flatness)

        polygons = []
        for subpath in csp:
            points = [
                (int(round(node[1][0] * CLIPPER_SCALE)),
                 int(round(node[1][1] * CLIPPER_SCALE)))
                for node in subpath
            ]
            # Drop a duplicated closing vertex; Clipper implies closure.
            if len(points) > 1 and points[0] == points[-1]:
                points.pop()
            if len(points) >= 2:
                polygons.append(points)

        closed = "z" in geometry.lower()
        return polygons, closed

    @staticmethod
    def polygons_to_d(polygons):
        commands = []
        for polygon in polygons:
            points = [
                "{:.4f},{:.4f}".format(x / CLIPPER_SCALE, y / CLIPPER_SCALE)
                for x, y in polygon
            ]
            commands.append("M " + " L ".join(points) + " Z")
        return " ".join(commands)


if __name__ == "__main__":
    OffsetSeries().run()
