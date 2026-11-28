import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import look from "../../../contracts/looks/default.json" with { type: "json" };
import contracts from "../../../contracts/looks/tokens.json" with { type: "json" };
import { App } from "./App";
import "./demo.css";

const cssTokens = {
  ...look.light,
  ...contracts.derivedTokens.dimensions,
  ...contracts.derivedTokens.radius[look.radius as keyof typeof contracts.derivedTokens.radius],
  ...contracts.derivedTokens.density[look.density as keyof typeof contracts.derivedTokens.density],
  ...contracts.derivedTokens.textSize[String(look.text_size) as keyof typeof contracts.derivedTokens.textSize].headings,
  "--font-body": contracts.typefaces[look.typeface.body as keyof typeof contracts.typefaces].family,
};
for (const [name, value] of Object.entries(cssTokens)) document.documentElement.style.setProperty(name, String(value));

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
