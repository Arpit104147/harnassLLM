import { type ReactNode, createContext, useContext, useMemo } from "react";
import { Chart } from "./Chart";
import { Flow } from "./Flow";
import { FunctionPlot } from "./FunctionPlot";
import { GraphPicture } from "./GraphPicture";
import { Sequence } from "./Sequence";
import { Sort } from "./Sort";
import { Timeline } from "./Timeline";
import { Tree } from "./Tree";
import { isCopied } from "./copied";
import { type Picture, readPicture } from "./read";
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

/** What the answer around a picture was asked for */
export const QuestionContext = createContext<string | undefined>(undefined);

/** The drawing of a `picture` block, or `otherwise` when it cannot be read. The answer says if one is left out. */
export function PictureBlock({ code, otherwise }: { code: string; otherwise: ReactNode }) {
  const question = useContext(QuestionContext);
  const picture = useMemo(() => readPicture(code), [code]);
  if (!picture) return otherwise;
  if (isCopied(picture, question)) return null;
  // Keyed by the text, so another picture starts at its first step
  return <figure key={code} className="picture">{draw(picture)}</figure>;
}

export function PicturePlaceholder() {
  return (
    <div className="picture picture-wait" role="status">
      Drawing a picture…
    </div>
  );
}
