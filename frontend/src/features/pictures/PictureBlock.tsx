import { type ReactNode, useMemo } from "react";
import { Chart } from "./Chart";
import { Flow } from "./Flow";
import { FunctionPlot } from "./FunctionPlot";
import { GraphPicture } from "./GraphPicture";
import { Sequence } from "./Sequence";
import { Sort } from "./Sort";
import { Timeline } from "./Timeline";
import { Tree } from "./Tree";
import { isCopiedExample, type Picture, readPicture } from "./read";
import "./pictures.css";

function draw(picture: Picture) {
  switch (picture.kind) {
    case "tree":
      return <Tree {...picture} />;
    case "sort":
      return <Sort {...picture} />;
    case "sequence":
      return <Sequence {...picture} />;
    case "graph":
      return <GraphPicture {...picture} />;
    case "flow":
      return <Flow {...picture} />;
    case "timeline":
      return <Timeline {...picture} />;
    case "function":
      return <FunctionPlot {...picture} />;
    case "chart":
      return <Chart {...picture} />;
  }
}

/** The drawing of a `picture` block, or `otherwise` when it cannot be read. */
export function PictureBlock({
  code,
  question,
  otherwise,
}: {
  code: string;
  question?: string;
  otherwise: ReactNode;
}) {
  const raw = useMemo(() => readPicture(code), [code]);
  if (!raw) return otherwise;
  if (isCopiedExample(raw, question)) return null;
  // Keyed by the text, so another picture starts at its first step
  return <figure key={code} className="picture">{draw(raw)}</figure>;
}

export function PicturePlaceholder() {
  return (
    <div className="picture picture-wait" role="status">
      Drawing a picture…
    </div>
  );
}
