// Settings for `remotion render` / `remotion studio`. ReelBox passes everything per render
// on the command line (props, public dir, codec, CRF, scale), so little is set here.
import { Config } from "@remotion/cli/config";

Config.setVideoImageFormat("jpeg");
Config.setJpegQuality(95);
Config.setOverwriteOutput(true);
