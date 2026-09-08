"""Camera viewfinder presentation and reproducible lens estimates."""

from __future__ import annotations

import html
import math
import re


def camera_physics(
    lens='50mm natural',
    framing='Medium close-up',
    depth='Natural depth of field',
    camera_height='Eye level',
    focus_mode='Subject lock',
    aperture='f/2.8',
):
    """Return reproducible full-frame camera estimates for the shot recipe."""
    match = re.search(r'(\d+(?:\.\d+)?)\s*mm', str(lens or '50mm'))
    focal_length = float(match.group(1)) if match else 50.0
    horizontal_fov = math.degrees(2.0 * math.atan(36.0 / (2.0 * focal_length)))
    vertical_fov = math.degrees(2.0 * math.atan(24.0 / (2.0 * focal_length)))
    aperture_match = re.search(r'f\s*/\s*(\d+(?:\.\d+)?)', str(aperture or 'f/2.8'))
    aperture_value = float(aperture_match.group(1)) if aperture_match else 2.8
    distances = {
        'Wide establishing shot': 8.0,
        'Medium close-up': 3.0,
        'Close-up': 1.6,
        'Over the shoulder': 2.2,
        'Extreme close-up': 0.65,
    }
    focus_window = {
        'Deep focus': 'foreground to background',
        'Natural depth of field': 'natural subject separation',
        'Shallow depth of field': 'soft background',
        'Very shallow focus': 'focused facial plane',
    }.get(str(depth or ''), 'natural subject separation')
    return {
        'sensor': 'full-frame 36×24 mm estimate',
        'focal_length_mm': round(focal_length, 2),
        'horizontal_fov_deg': round(horizontal_fov, 2),
        'vertical_fov_deg': round(vertical_fov, 2),
        'aperture_f': round(aperture_value, 2),
        'subject_distance_m': distances.get(str(framing or ''), 3.0),
        'depth_of_field': str(depth or 'Natural depth of field'),
        'camera_height': str(camera_height or 'Eye level'),
        'focus_mode': str(focus_mode or 'Subject lock'),
    }


def render_camera_preview(
    framing='Medium close-up',
    lens='50mm natural',
    depth='Natural depth of field',
    camera_height='Eye level',
    focus_mode='Subject lock',
    aperture='f/2.8',
    movement='Locked camera',
    lighting='Warm practical lighting',
):
    """Render a lightweight viewfinder preview from the saved camera recipe."""
    physics = camera_physics(lens, framing, depth, camera_height, focus_mode, aperture)
    scales = {
        'Wide establishing shot': (92, 62),
        'Medium close-up': (132, 106),
        'Close-up': (164, 142),
        'Over the shoulder': (146, 120),
        'Extreme close-up': (202, 182),
    }
    subject_width, subject_height = scales.get(str(framing), scales['Medium close-up'])
    lighting_colors = {
        'Warm practical lighting': ('#f59e0b', '#451a03'),
        'Soft daylight': ('#bae6fd', '#0c4a6e'),
        'Moody low key lighting': ('#a78bfa', '#1e1b4b'),
        'Cool moonlight': ('#93c5fd', '#172554'),
    }
    glow, shadow = lighting_colors.get(str(lighting), ('#fbbf24', '#1e293b'))
    safe_framing = html.escape(str(framing or 'Medium close-up'))
    safe_lens = html.escape(str(lens or '50mm natural'))
    safe_depth = html.escape(str(depth or 'Natural depth of field'))
    safe_height = html.escape(str(camera_height or 'Eye level'))
    safe_focus = html.escape(str(focus_mode or 'Subject lock'))
    safe_movement = html.escape(str(movement or 'Locked camera'))
    safe_lighting = html.escape(str(lighting or 'Warm practical lighting'))
    background_blur = '#475569' if str(depth) in {'Shallow depth of field', 'Very shallow focus'} else '#64748b'
    x = (360 - subject_width) / 2
    y = (218 - subject_height) / 2 + 10
    arrow = '→' if 'pan' in str(movement).casefold() or 'tracking' in str(movement).casefold() else ('↗' if 'push' in str(movement).casefold() else '↙' if 'pull' in str(movement).casefold() else '·')
    return (
        '<div style="background:#0f172a;border:1px solid #334155;border-radius:12px;padding:12px;color:#e2e8f0;font-family:system-ui,-apple-system,Segoe UI,sans-serif">'
        '<div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;margin-bottom:8px">'
        '<strong style="font-size:15px">Camera viewfinder</strong>'
        f'<span style="font-size:12px;color:#94a3b8">{safe_lens} · {html.escape(str(aperture))}</span></div>'
        f'<svg viewBox="0 0 360 218" role="img" aria-label="Camera preview for {safe_framing}" style="display:block;width:100%;height:auto;background:{shadow};border-radius:8px">'
        f'<rect x="0" y="0" width="360" height="218" fill="{shadow}" />'
        f'<circle cx="72" cy="54" r="42" fill="{glow}" opacity=".22" /><circle cx="302" cy="158" r="60" fill="{glow}" opacity=".10" />'
        '<g stroke="#94a3b8" stroke-opacity=".35" stroke-width="1"><line x1="120" y1="0" x2="120" y2="218"/><line x1="240" y1="0" x2="240" y2="218"/><line x1="0" y1="73" x2="360" y2="73"/><line x1="0" y1="145" x2="360" y2="145"/></g>'
        f'<rect x="{x:g}" y="{y:g}" width="{subject_width}" height="{subject_height}" rx="22" fill="#cbd5e1" opacity=".92" />'
        f'<circle cx="180" cy="{y + subject_height * .31:g}" r="{max(15, subject_width * .14):g}" fill="#0f172a" opacity=".85" />'
        f'<path d="M {x + subject_width * .23:g} {y + subject_height * .95:g} Q 180 {y + subject_height * .53:g} {x + subject_width * .77:g} {y + subject_height * .95:g}" fill="#1e293b" opacity=".9" />'
        f'<rect x="{x + 8:g}" y="{y + 8:g}" width="{max(10, subject_width - 16):g}" height="{max(10, subject_height - 16):g}" rx="18" fill="none" stroke="{glow}" stroke-width="2" opacity=".8" />'
        f'<text x="16" y="24" fill="#e2e8f0" font-size="11">{safe_height} · {safe_focus}</text>'
        f'<text x="344" y="24" text-anchor="end" fill="#f8fafc" font-size="18">{html.escape(arrow)}</text>'
        f'<text x="16" y="204" fill="#cbd5e1" font-size="11">{safe_lighting} · {safe_depth} · {safe_movement}</text>'
        '</svg>'
        f'<div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:8px;font-size:11px;color:#cbd5e1"><span>FOV {physics["horizontal_fov_deg"]:.1f}° H × {physics["vertical_fov_deg"]:.1f}° V</span><span>Subject distance ≈ {physics["subject_distance_m"]:.2f} m</span><span>Full-frame estimate</span></div>'
        '</div>'
    )
