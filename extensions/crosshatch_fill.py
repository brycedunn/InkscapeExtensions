#!/usr/bin/env python3
# coding=utf-8
"""
Crosshatch Fill - an Inkscape 1.x extension.

Fills selected shapes with a programmable crosshatch pattern built from real
line geometry (not an SVG <pattern>), so the result is directly usable for
pen plotting, vinyl cutting and CAM workflows.

Features
--------
* N hatch sets (1 = single hatch, 2 = classic crosshatch, 3+ = multi-hatch)
* Independent primary angle and inter-set angular offset
* Uniform or gradient spacing, with a configurable gradient axis
* True geometric clipping via scanline intersection (honours fill-rule),
  SVG clip-path clipping, or bounding-box only
* Output as a single consolidated path (plotter friendly) or one path per line

Usage
-----
Select one or more shapes, then Extensions > Generate from Path >
Crosshatch Fill. Tick Inkscape's own "Live preview" box in the dialog to see
changes as you adjust parameters; enable "Fast preview" below it if the shape
is complex enough that live preview lags.

Angles are measured counter-clockwise from horizontal *as seen on canvas*
(0 deg = horizontal, 45 deg = "/", 90 deg = vertical). The extension negates
internally to compensate for SVG's downward y-axis.

License: GPL-2.0-or-later
"""

import math

import inkex
from inkex import bezier


# Hard ceiling on generated hatch lines per set, per object. Guards against a
# runaway loop if spacing collapses toward zero on a huge bounding box.
MAX_LINES_PER_SET = 20000

# Bezier flattening tolerance, in user units. Smaller = more faithful clipping
# against curved boundaries, at the cost of more edges in the scanline pass.
FLATTEN_TOLERANCE = 0.2

# Fast-preview overrides.
PREVIEW_MAX_LINES = 400
PREVIEW_FLATTEN_TOLERANCE = 1.5


# ---------------------------------------------------------------------------
# Small geometry helpers
# ---------------------------------------------------------------------------

def rotate_pt(x, y, cos_a, sin_a):
    """Rotate (x, y) about the origin given precomputed cos/sin."""
    return (x * cos_a - y * sin_a, x * sin_a + y * cos_a)


def polys_to_edges(polys, cos_a, sin_a):
    """Rotate every polygon into the hatch frame and return a flat edge list.

    Each polygon is implicitly closed, matching how a renderer fills an open
    subpath. Returns tuples of (x1, y1, x2, y2) plus the rotated y-extent.
    """
    edges = []
    ymin = math.inf
    ymax = -math.inf

    for poly in polys:
        rot = [rotate_pt(px, py, cos_a, sin_a) for px, py in poly]
        if len(rot) < 2:
            continue
        # Implicit close.
        if abs(rot[0][0] - rot[-1][0]) > 1e-9 or abs(rot[0][1] - rot[-1][1]) > 1e-9:
            rot.append(rot[0])

        for i in range(len(rot) - 1):
            x1, y1 = rot[i]
            x2, y2 = rot[i + 1]
            edges.append((x1, y1, x2, y2))
            ymin = min(ymin, y1, y2)
            ymax = max(ymax, y1, y2)

    return edges, ymin, ymax


def scanline_spans(edges, y, fill_rule):
    """Return inside x-spans where the horizontal line at `y` crosses `edges`.

    Implements both the non-zero winding and even-odd fill rules so the hatch
    respects holes exactly the way Inkscape renders them. Half-open vertex
    testing (y1 <= y < y2) avoids double-counting shared vertices.
    """
    crossings = []
    for x1, y1, x2, y2 in edges:
        if y1 == y2:
            continue  # Horizontal edge contributes no crossing.
        if (y1 <= y < y2) or (y2 <= y < y1):
            t = (y - y1) / (y2 - y1)
            crossings.append((x1 + t * (x2 - x1), 1 if y2 > y1 else -1))

    if len(crossings) < 2:
        return []

    crossings.sort(key=lambda c: c[0])
    spans = []

    if fill_rule == "evenodd":
        for i in range(0, len(crossings) - 1, 2):
            spans.append((crossings[i][0], crossings[i + 1][0]))
    else:  # nonzero
        winding = 0
        start = None
        for x, direction in crossings:
            was_inside = winding != 0
            winding += direction
            now_inside = winding != 0
            if not was_inside and now_inside:
                start = x
            elif was_inside and not now_inside and start is not None:
                spans.append((start, x))
                start = None

    return spans


# ---------------------------------------------------------------------------
# Extension
# ---------------------------------------------------------------------------

class CrosshatchFill(inkex.EffectExtension):
    """Generate crosshatch line geometry inside the selected shapes."""

    # -- argument wiring ---------------------------------------------------

    def add_arguments(self, pars):
        pars.add_argument("--tab", default="geometry")

        # Geometry
        pars.add_argument("--units", default="mm")
        pars.add_argument("--hatch_distance", type=float, default=2.0)
        pars.add_argument("--primary_angle", type=float, default=45.0)
        pars.add_argument("--cross_angle", type=float, default=90.0)
        pars.add_argument("--num_sets", type=int, default=2)

        # Gradient spacing
        pars.add_argument("--use_gradient", type=inkex.Boolean, default=False)
        pars.add_argument("--dist_min", type=float, default=1.0)
        pars.add_argument("--dist_max", type=float, default=6.0)
        pars.add_argument("--gradient_axis", default="auto")
        pars.add_argument("--gradient_angle", type=float, default=90.0)

        # Clipping / output
        pars.add_argument("--clip_mode", default="intersect")
        pars.add_argument("--min_length", type=float, default=0.0)
        pars.add_argument("--single_path", type=inkex.Boolean, default=True)
        pars.add_argument("--keep_original", type=inkex.Boolean, default=True)

        # Styling
        pars.add_argument("--stroke_color", default="#000000ff")
        pars.add_argument("--stroke_width", type=float, default=0.25)
        pars.add_argument("--line_cap", default="butt")

        # Preview
        pars.add_argument("--fast_preview", type=inkex.Boolean, default=False)

    # -- entry point -------------------------------------------------------

    def effect(self):
        shapes = [
            el for el in self.svg.selection.rendering_order().values()
            if isinstance(el, inkex.ShapeElement)
            and not isinstance(el, (inkex.Group, inkex.Layer, inkex.Use))
        ]
        # Descend into any selected groups.
        for el in self.svg.selection.rendering_order().values():
            if isinstance(el, (inkex.Group, inkex.Layer)):
                shapes.extend(
                    d for d in el.descendants()
                    if isinstance(d, inkex.ShapeElement)
                    and not isinstance(d, (inkex.Group, inkex.Layer, inkex.Use))
                )

        if not shapes:
            raise inkex.AbortExtension(
                "Select at least one path or shape to crosshatch."
            )

        opts = self.options
        scale = self.svg.unittouu("1" + opts.units)

        cfg = {
            "spacing": max(opts.hatch_distance * scale, 1e-4),
            "dist_min": max(opts.dist_min * scale, 1e-4),
            "dist_max": max(opts.dist_max * scale, 1e-4),
            "min_length": max(opts.min_length * scale, 0.0),
            "stroke_width": max(opts.stroke_width * scale, 1e-6),
            "num_sets": max(1, min(int(opts.num_sets), 8)),
            "fast": bool(opts.fast_preview),
        }

        if cfg["fast"] and opts.clip_mode == "intersect":
            cfg["clip_mode"] = "bbox"
        else:
            cfg["clip_mode"] = opts.clip_mode

        made_any = False
        for shape in shapes:
            if self.hatch_shape(shape, cfg):
                made_any = True

        if not made_any:
            raise inkex.AbortExtension(
                "No hatch lines were produced. Try a smaller spacing value, or "
                "check that the selection encloses a non-empty area."
            )

    # -- per-shape work ----------------------------------------------------

    def hatch_shape(self, elem, cfg):
        """Build and insert the hatch group for one shape. Returns True on success."""
        polys = self.flatten_to_polygons(elem, cfg["fast"])
        if not polys:
            return False

        xs = [p[0] for poly in polys for p in poly]
        ys = [p[1] for poly in polys for p in poly]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        if bbox[2] - bbox[0] < 1e-9 or bbox[3] - bbox[1] < 1e-9:
            return False

        fill_rule = "evenodd" if "evenodd" in str(
            elem.specified_style().get("fill-rule", "nonzero")
        ) else "nonzero"

        segments = []
        for set_index in range(cfg["num_sets"]):
            angle_deg = self.options.primary_angle + set_index * self.options.cross_angle
            segments.extend(
                self.build_hatch_set(polys, bbox, angle_deg, fill_rule, cfg)
            )

        if cfg["min_length"] > 0.0:
            segments = [
                s for s in segments
                if math.hypot(s[2] - s[0], s[3] - s[1]) >= cfg["min_length"]
            ]

        if not segments:
            return False

        self.insert_hatch_group(elem, segments, cfg)
        return True

    def flatten_to_polygons(self, elem, fast):
        """Flatten the element's geometry to polylines in absolute user units."""
        try:
            path = elem.path.transform(elem.composed_transform())
        except Exception:
            return []

        csp = path.to_superpath()
        if not csp:
            return []

        tol = PREVIEW_FLATTEN_TOLERANCE if fast else FLATTEN_TOLERANCE
        bezier.cspsubdiv(csp, tol)

        polys = []
        for sub in csp:
            pts = [(node[1][0], node[1][1]) for node in sub]
            if len(pts) >= 2:
                polys.append(pts)
        return polys

    # -- hatch construction ------------------------------------------------

    def build_hatch_set(self, polys, bbox, angle_deg, fill_rule, cfg):
        """Generate one family of parallel lines at `angle_deg`.

        The trick that keeps this simple: instead of intersecting slanted lines
        against the geometry, we rotate the *geometry* by -angle so every hatch
        line becomes a plain horizontal scanline, run the intersection there,
        then rotate the resulting segments back.
        """
        # Negate so that on-canvas angles read counter-clockwise despite SVG's
        # downward y-axis.
        angle = math.radians(-angle_deg)
        cos_f, sin_f = math.cos(-angle), math.sin(-angle)   # into hatch frame
        cos_b, sin_b = math.cos(angle), math.sin(angle)     # back out

        edges, ymin, ymax = polys_to_edges(polys, cos_f, sin_f)
        if not edges or ymin >= ymax:
            return []

        # X-extent in the rotated frame, needed for the unclipped modes.
        xs_rot = [e[0] for e in edges] + [e[2] for e in edges]
        xmin, xmax = min(xs_rot), max(xs_rot)

        offsets = self.hatch_offsets(
            ymin, ymax, (xmin + xmax) / 2.0, angle, bbox, cfg
        )
        clip_mode = cfg["clip_mode"]
        segments = []

        for y in offsets:
            if clip_mode == "intersect":
                spans = scanline_spans(edges, y, fill_rule)
            else:
                spans = [(xmin, xmax)]

            for x0, x1 in spans:
                if x1 - x0 < 1e-9:
                    continue
                ax, ay = rotate_pt(x0, y, cos_b, sin_b)
                bx, by = rotate_pt(x1, y, cos_b, sin_b)
                segments.append((ax, ay, bx, by))

        return segments

    def hatch_offsets(self, ymin, ymax, xmid, angle, bbox, cfg):
        """Yield hatch-line offsets along the rotated y-axis.

        Uniform mode snaps offsets to a global grid so that separately hatched
        objects stay in register with one another. Gradient mode walks forward,
        recomputing the step from the line's position along the gradient axis.
        """
        offsets = []

        if not self.options.use_gradient or abs(cfg["dist_max"] - cfg["dist_min"]) < 1e-9:
            step = cfg["spacing"] if not self.options.use_gradient else cfg["dist_min"]
            y = math.floor(ymin / step) * step
            while y <= ymax:
                if y >= ymin:
                    offsets.append(y)
                y += step
                if len(offsets) > MAX_LINES_PER_SET:
                    raise inkex.AbortExtension(
                        "Spacing is too small for this shape ({} lines and counting). "
                        "Increase the hatch distance.".format(MAX_LINES_PER_SET)
                    )
            return self.cap_for_preview(offsets, cfg)

        gx, gy, pmin, pmax = self.gradient_axis(angle, bbox)
        span = pmax - pmin
        d_min, d_max = cfg["dist_min"], cfg["dist_max"]

        y = ymin
        while y <= ymax:
            offsets.append(y)
            # Anchor: the point of this hatch line level with the middle of
            # the shape, rotated back into absolute coordinates, then
            # projected onto the axis.
            ax, ay = rotate_pt(xmid, y, math.cos(angle), math.sin(angle))
            u = 0.0 if span < 1e-9 else (ax * gx + ay * gy - pmin) / span
            u = min(1.0, max(0.0, u))
            step = max(d_min + u * (d_max - d_min), 1e-4)
            y += step
            if len(offsets) > MAX_LINES_PER_SET:
                raise inkex.AbortExtension(
                    "Gradient spacing is too small for this shape. Increase the "
                    "minimum distance."
                )

        return self.cap_for_preview(offsets, cfg)

    def cap_for_preview(self, offsets, cfg):
        """Thin out the line list in fast-preview mode to keep the dialog snappy."""
        if not cfg["fast"] or len(offsets) <= PREVIEW_MAX_LINES:
            return offsets
        stride = int(math.ceil(len(offsets) / float(PREVIEW_MAX_LINES)))
        return offsets[::stride]

    def gradient_axis(self, angle, bbox):
        """Return the gradient direction vector plus its bbox projection range.

        'auto' aligns the gradient with the hatch's own offset axis, which is
        the only orientation that produces a full density sweep; an axis
        parallel to the lines collapses to uniform spacing, which is handled
        gracefully rather than treated as an error.
        """
        mode = self.options.gradient_axis
        if mode == "auto":
            gx, gy = -math.sin(angle), math.cos(angle)
        elif mode == "horizontal":
            gx, gy = 1.0, 0.0
        elif mode == "vertical":
            gx, gy = 0.0, 1.0
        else:  # custom
            a = math.radians(-self.options.gradient_angle)
            gx, gy = math.cos(a), math.sin(a)

        x0, y0, x1, y1 = bbox
        projections = [
            cx * gx + cy * gy
            for cx, cy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))
        ]
        return gx, gy, min(projections), max(projections)

    # -- SVG output --------------------------------------------------------

    def insert_hatch_group(self, elem, segments, cfg):
        """Insert the generated geometry as a sibling just beneath `elem`."""
        parent = elem.getparent()
        if parent is None:
            parent = self.svg

        group = inkex.Group()
        group.label = "Crosshatch"

        # Geometry was computed in absolute user units. Cancelling the parent's
        # composed transform makes those coordinates render 1:1 and keeps the
        # stroke width honest under any ancestor scaling. A Transform is falsey
        # exactly when it is the identity, so this skips the no-op attribute.
        inverse = -parent.composed_transform()
        if inverse:
            group.transform = inverse

        color, opacity = self.parse_color()
        style = {
            "fill": "none",
            "stroke": color,
            "stroke-width": str(cfg["stroke_width"]),
            "stroke-linecap": self.options.line_cap,
            "stroke-linejoin": "round",
        }
        if opacity < 1.0:
            style["stroke-opacity"] = "{:.4f}".format(opacity)
        if cfg["fast"]:
            style["stroke"] = "#888888"
            style["stroke-dasharray"] = "2,2"
        group.style = inkex.Style(style)

        if self.options.single_path:
            data = " ".join(
                "M {:.6f},{:.6f} L {:.6f},{:.6f}".format(*seg) for seg in segments
            )
            node = inkex.PathElement()
            node.set("d", data)
            group.add(node)
        else:
            for seg in segments:
                node = inkex.PathElement()
                node.set("d", "M {:.6f},{:.6f} L {:.6f},{:.6f}".format(*seg))
                group.add(node)

        if cfg["clip_mode"] == "clip":
            self.apply_clip_path(group, elem)

        parent.insert(parent.index(elem), group)

        if not self.options.keep_original:
            elem.delete()

    def apply_clip_path(self, group, elem):
        """Clip the hatch group with a copy of the source outline.

        Cheap and pixel-exact on screen, but the underlying line geometry is
        left untrimmed - fine for display, wrong for anything that exports raw
        paths to a plotter or cutter. Use 'intersect' for those.
        """
        clip = self.svg.defs.add(inkex.ClipPath())
        clip.set("clipPathUnits", "userSpaceOnUse")

        outline = inkex.PathElement()
        outline.set("d", str(elem.path.transform(elem.composed_transform())))
        rule = elem.specified_style().get("fill-rule", "nonzero")
        outline.style = inkex.Style({"fill-rule": str(rule)})
        clip.add(outline)

        group.set("clip-path", "url(#{})".format(clip.get_id()))

    def parse_color(self):
        """Normalise Inkscape's colour parameter to (#rrggbb, alpha).

        The colour widget hands back an RGBA integer as a string; typed or
        stored values may arrive as hex instead. Accept both.
        """
        raw = self.options.stroke_color
        try:
            value = int(str(raw))
            if value < 0:
                value += 1 << 32
            rgb = (value >> 8) & 0xFFFFFF
            alpha = (value & 0xFF) / 255.0
            return "#{:06x}".format(rgb), alpha
        except (TypeError, ValueError):
            pass

        text = str(raw).strip()
        if text.startswith("#") and len(text) == 9:
            return text[:7], int(text[7:9], 16) / 255.0
        return text if text else "#000000", 1.0


if __name__ == "__main__":
    CrosshatchFill().run()
