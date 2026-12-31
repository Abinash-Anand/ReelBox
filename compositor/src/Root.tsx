import React from "react";
import { Composition } from "remotion";
import { Reel } from "./Reel";
import type { ReelProps } from "./props";

// Studio-only placeholder: ReelBox always passes real props (render.py: --props).
const placeholder: ReelProps = {
  fps: 30, frames: 30, width: 1080, height: 1920, font_src: "font.ttf", font_family: "Caption",
  safe_left: 65, safe_top: 269, safe_right: 1015, safe_bottom: 1459,
  caption_color: "#FFFFFF", highlight_color: "#FFD400", highlight: true,
  accent_color: "#FFD400", outline_color: "#000000", outline_px: 4, shadow_px: 2,
  line_spacing: 1.15, captions_reserve: 300,
  look: {
    punch_ease: [0.33, 0, 0.2, 1], drift_ease: [0.45, 0, 0.55, 1], active_scale: 1.12,
    caption_rise_px: 24, scrim_opacity: 0.55, scrim_height: 0.34, progress_bar: true,
    progress_px: 6, card_slide_px: 160, pop_from: 0.55, whip_blur_px: 60, blur_px: 40,
    scale_fade_from: 1.15, plate_crf: 12, video_crf: 10, concurrency: null,
    timeout_s: 3600,
  },
  pop_font_size: 120, pop_y: 650, card_font_size: 72, card_box_color: "#111111",
  card_box_opacity: 0.7, vignette: 0,
  plates: [], captions: [], overlays: [], broll: [], title: null,
};

export const Root: React.FC = () => (
  <Composition
    id="Reel"
    component={Reel}
    defaultProps={placeholder}
    durationInFrames={placeholder.frames}
    fps={placeholder.fps}
    width={placeholder.width}
    height={placeholder.height}
    calculateMetadata={({ props }) => ({
      durationInFrames: props.frames, fps: props.fps, width: props.width, height: props.height,
    })}
  />
);
