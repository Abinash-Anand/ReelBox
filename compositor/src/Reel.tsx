// The Reel: plates (with camera and transitions), b-roll, vignette, scrim and captions,
// cue overlays, title card and progress bar, in that order from the bottom.
import React, { useEffect, useState } from "react";
import { AbsoluteFill, Sequence, continueRender, delayRender, staticFile } from "remotion";
import { Captions } from "./components/Captions";
import { BrollLayer, Overlays, ProgressBar, TitleCard, Vignette } from "./components/Overlays";
import { PlateView } from "./components/PlateView";
import type { ReelProps } from "./props";

const useFont = (family: string, src: string): void => {
  const [handle] = useState(() => delayRender(`Loading the caption font ${family}`));
  useEffect(() => {
    const face = new FontFace(family, `url(${staticFile(src)})`);
    face.load().then((loaded) => {
      document.fonts.add(loaded);
      continueRender(handle);
    }).catch((err: unknown) => {
      console.error(err);
      continueRender(handle);  // a missing font must not hang the render: fall back
    });
  }, [family, src, handle]);
};

export const Reel: React.FC<ReelProps> = (p) => {
  useFont(p.font_family, p.font_src);
  return (
    <AbsoluteFill style={{ backgroundColor: "black", overflow: "hidden" }}>
      {p.plates.map((plate, n) => (
        <Sequence key={`plate${n}`} from={plate.start} durationInFrames={plate.frames}>
          <PlateView plate={plate} next={p.plates[n + 1] ?? null} look={p.look}
                     width={p.width} height={p.height} index={n} />
        </Sequence>
      ))}
      {p.broll.map((b, n) => (
        <Sequence key={`broll${n}`} from={b.start} durationInFrames={Math.max(1, b.end - b.start)}>
          <BrollLayer b={b} width={p.width} height={p.height} />
        </Sequence>
      ))}
      <Vignette strength={p.vignette} />
      <Captions p={p} />
      <Overlays p={p} />
      <TitleCard p={p} />
      <ProgressBar p={p} />
    </AbsoluteFill>
  );
};
