"""Linear portal window compositor for the sector renderer.

A portal is a symmetric pair of linedefs of any sidedness (``special = 8``,
``tag`` = partner index) owned by ``shared.sector_map``.  The base BSP pass
draws the source line as a wall band (an equal-height two-sided edge is a
window too) and records its visible part.  This
module renders the *paired* space once into a throwaway internal frame and
copies only those columns back — before the single upscale, so there is no
second ``Surface`` and no extra scaling pass.

The virtual camera is placed by ``SectorMap.portal_transform(..., view=True)``:
just behind the destination line, looking into its room.  The destination line
itself is excluded from the virtual pass (it is the threshold, not scenery).
The virtual pass is also clipped to the destination half-plane: the camera
stands just outside that room, and at oblique angles its own room would
otherwise be painted between the camera and the doorway. Recursion is
disabled by passing no portal spans to the virtual pass.
"""
from __future__ import annotations

from engine.constants import CAM_Z
from engine.framebuffer import Frame

# One scratch buffer per resolution, reused every frame.  A portal compositor
# never allocates a full-screen Surface of its own.
_scratch: Frame | None = None


def _frame(iw: int, ih: int) -> Frame:
    global _scratch
    if _scratch is None or _scratch.iw != iw or _scratch.ih != ih:
        _scratch = Frame(iw, ih)
    return _scratch


def composite(main, spans, scene, camera, vh, vy,
              iw, ih, iw_f, ih_f, fwidths, view) -> None:
    """Paint every recorded portal band with the view from its paired space.

    ``spans`` is a list of ``(col, y0, y1, depth, linedef)`` in ray-column
    space; the caller has already dropped columns owned by a nearer wall.
    ``main`` and the scratch frame share the internal grid, so each column is
    one bulk strided copy of RGB bytes.
    """
    if not spans or scene is None:
        return
    pairs = getattr(scene, "portal_pairs", None)
    if not pairs:
        return
    from engine import sector_render

    groups: dict[int, list] = {}
    for span in spans:
        li = span[4]
        if li in pairs:
            groups.setdefault(li, []).append(span)
    if not groups:
        return
    px, py, pa = camera
    sm = scene.sm
    for li, cols in groups.items():
        lj = pairs[li]
        # A one-way portal is a window only from its source's FRONT face. The
        # back face of a two-sided line stays a plain doorway, so a walker in
        # the neighbouring room does not see through the one-way link.
        if sm.linedefs[li].portal_one_way:
            src_frame = sm._line_frame(li, sm.linedefs, sm.verts)
            if src_frame is None:
                continue
            d_cam = ((px - src_frame[0]) * src_frame[4]
                     + (py - src_frame[1]) * src_frame[5])
            if d_cam * sm._line_front_sign(li, src_frame) <= 0.0:
                continue
        # ``view=False`` gives a point just inside the destination room: that
        # is where the floor/eye height comes from.  ``view=True`` is the
        # mirrored camera used for the image itself.
        inside = sm.portal_transform(li, px, py, pa, False, pairs)
        virtual = sm.portal_transform(li, px, py, pa, True, pairs)
        if inside is None or virtual is None:
            continue
        vx, vy_cam, va = virtual
        eye = scene.floor_at(inside[0], inside[1]) + CAM_Z
        # The virtual camera stands OUTSIDE the destination room, on the other
        # side of its threshold.  Without a half-plane clip its own room is
        # drawn between the camera and the doorway; at oblique angles that
        # room fills the window.  Keep only the side the physical crossing
        # lands on (the side ``inside`` is on).
        dst_frame = sm._line_frame(lj, sm.linedefs, sm.verts)
        if dst_frame is None:
            continue
        ox, oy, _tx, _ty, nx, ny, _length = dst_frame
        d_inside = (inside[0] - ox) * nx + (inside[1] - oy) * ny
        clip_half = (ox, oy, nx, ny, 1.0 if d_inside >= 0.0 else -1.0)
        scratch = _frame(iw_f, ih_f)
        sector_render.bsp_clipped_frame(
            vh, vy, [float(view)] * iw,
            frame=scratch,
            camera=(vx, vy_cam, va),
            eye=eye,
            upscale=False,
            portal_spans=None,
            # The source threshold belongs to the room the camera left: in an
            # editor-drawn map both portals can sit in the SAME sector, so the
            # virtual camera would otherwise see the source wall inside the
            # window and the portal reads as a brick wall.
            ignore_lines={lj, li},
            sector_point=(inside[0], inside[1]),
            clip_half=clip_half)
        ys = sector_render._fb_ys
        for col, y0, y1, _depth, _li in cols:
            x0, x1 = fwidths[col]
            fy0, fy1 = ys(y0, y1, ih, ih_f)
            if fy1 <= fy0:
                continue
            for fx in range(x0, x1):
                main.copy_column_from(scratch, fx, fy0, fy1)
