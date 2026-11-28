import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { applyLook } from "./look";
import "./demo.css";

applyLook(document.documentElement);

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
