// Kinetic captions: each caption springs up into place; the spoken word is lit and sprung
// to look.active_scale; a dark gradient scrim sits behind while captions show.
import React from "react";
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { rgba } from "../ease";
import type { Caption, ReelProps } from "../props";

const FADE = 6; // frames the scrim takes to come and go

export const textEdge = (outline: number, color: string, shadow: number): React.CSSProperties => ({
  WebkitTextStroke: outline > 0 ? `${outline * 2}px ${color}` : undefined,
  paintOrder: "stroke fill",
  textShadow: shadow > 0 ? `0 ${shadow}px ${shadow * 2}px rgba(0,0,0,0.55)` : undefined,
});

const CaptionView: React.FC<{ cap: Caption; p: ReelProps }> = ({ cap, p }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  if (frame < cap.start || frame >= cap.end) {
    return null;
  }
  const local = frame - cap.start;
  const enter = spring({ frame: local, fps, config: { damping: 16, stiffness: 190, mass: 0.7 } });
  const pop = cap.pop > 1
    ? 1 + (cap.pop - 1) * Math.sin(Math.PI * Math.min(1, local / (0.24 * fps)))
    : 1;
  const words = cap.lines.flat();
  let lit = -1;
  for (let k = 0; k < words.length; k++) {
    if (words[k].start <= frame) {
      lit = k;
    }
  }
  const bottom = p.height - (p.safe_bottom - p.outline_px - p.shadow_px);
  let k = -1;
  return (
    <div style={{
      position: "absolute", left: p.safe_left, width: p.safe_right - p.safe_left, bottom,
      textAlign: "center", fontFamily: p.font_family, fontSize: cap.font_size,
      lineHeight: p.line_spacing, color: p.caption_color,
      opacity: interpolate(enter, [0, 0.6], [0, 1], { extrapolateRight: "clamp" }),
      transform: `translateY(${(1 - enter) * p.look.caption_rise_px}px) scale(${pop})`,
      transformOrigin: "50% 100%",
      ...textEdge(p.outline_px, p.outline_color, p.shadow_px),
    }}>
      {cap.lines.map((line, n) => (
        <div key={n} style={{ whiteSpace: "nowrap" }}>
          {line.map((w, m) => {
            k += 1;
            const active = p.highlight && k === lit;
            const on = spring({ frame: frame - w.start, fps,
                                config: { damping: 12, stiffness: 260, mass: 0.6 } });
            const nextStart = words[k + 1]?.start ?? cap.end;
            const off = spring({ frame: frame - nextStart, fps,
                                 config: { damping: 14, stiffness: 220, mass: 0.6 } });
            const grow = p.highlight ? Math.max(0, on - off) : 0;
            const scale = 1 + (p.look.active_scale - 1) * grow;
            const color = w.accent ? p.accent_color : active ? p.highlight_color : p.caption_color;
            return (
              <span key={m} style={{ display: "inline-block", color,
                                     transform: `scale(${scale})`, transformOrigin: "50% 70%",
                                     margin: `0 ${cap.font_size * 0.12}px` }}>
                {w.text}
              </span>
            );
          })}
        </div>
      ))}
    </div>
  );
};

/** Opacity of the scrim at `frame`: up while a caption shows, eased in and out. */
const scrimAt = (captions: Caption[], frame: number): number => {
  let best = 0;
  for (const c of captions) {
    const v = interpolate(frame, [c.start - FADE, c.start, c.end, c.end + FADE], [0, 1, 1, 0],
                          { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
    best = Math.max(best, v);
  }
  return best;
};

export const Captions: React.FC<{ p: ReelProps }> = ({ p }) => {
  const frame = useCurrentFrame();
  const scrim = p.look.scrim_opacity > 0 ? scrimAt(p.captions, frame) : 0;
  return (
    <AbsoluteFill>
      {scrim > 0 ? (
        <div style={{
          position: "absolute", left: 0, right: 0, bottom: 0,
          height: p.height * p.look.scrim_height, opacity: scrim,
          background: `linear-gradient(to top, ${rgba("#000000", p.look.scrim_opacity)} 0%, `
            + `${rgba("#000000", p.look.scrim_opacity * 0.6)} 45%, rgba(0,0,0,0) 100%)`,
        }} />
      ) : null}
      {p.captions.map((c, n) => <CaptionView key={n} cap={c} p={p} />)}
    </AbsoluteFill>
  );
};
