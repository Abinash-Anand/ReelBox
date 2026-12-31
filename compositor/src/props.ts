// Mirror of CompositorProps in src/reelbox/contracts.py (props.schema.json is generated
// from it; tests/test_compositor.py checks both stay in step). Times are composition
// frames, positions canvas pixels (1080x1920).

export type Bezier = [number, number, number, number];

export type Look = {
  punch_ease: Bezier;
  drift_ease: Bezier;
  active_scale: number;
  caption_rise_px: number;
  scrim_opacity: number;
  scrim_height: number;
  progress_bar: boolean;
  progress_px: number;
  card_slide_px: number;
  pop_from: number;
  whip_blur_px: number;
  blur_px: number;
  scale_fade_from: number;
  plate_crf: number;
  video_crf: number;
  concurrency: number | null;
  timeout_s: number;
};

export type CameraMove = {
  kind: "punch" | "drift";
  start: number;
  end: number;
  scale_from: number;
  scale_to: number;
  ramp: number;
};

export type TransitionKind = "none" | "crossfade" | "dip" | "zoom" | "whip" | "blur";

export type Plate = {
  src: string;
  start: number;
  frames: number;
  width: number;
  height: number;
  box_width: number;
  box_height: number;
  track: [number, number][];
  anchor_y: number;
  moves: CameraMove[];
  transition: TransitionKind;
  overlap: number;
};

export type CaptionWord = { text: string; start: number; accent: boolean };

export type Caption = {
  start: number;
  end: number;
  lines: CaptionWord[][];
  font_size: number;
  pop: number;
};

export type Overlay = {
  kind: "keyword_pop" | "stat_card";
  start: number;
  end: number;
  text: string;
};

export type Broll = { src: string; start: number; end: number; photo: boolean; fade: number };

export type Title = {
  lines: string[];
  font_size: number;
  top: number;
  end: number;
  fade_in: number;
  fade_out: number;
  outline_px: number;
  blur: number;
};

export type ReelProps = {
  fps: number;
  frames: number;
  width: number;
  height: number;
  font_src: string;
  font_family: string;
  safe_left: number;
  safe_top: number;
  safe_right: number;
  safe_bottom: number;
  caption_color: string;
  highlight_color: string;
  highlight: boolean;
  accent_color: string;
  outline_color: string;
  outline_px: number;
  shadow_px: number;
  line_spacing: number;
  captions_reserve: number;
  look: Look;
  pop_font_size: number;
  pop_y: number;
  card_font_size: number;
  card_box_color: string;
  card_box_opacity: number;
  vignette: number;
  plates: Plate[];
  captions: Caption[];
  overlays: Overlay[];
  broll: Broll[];
  title: Title | null;
};
