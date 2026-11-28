import { createRoot } from "react-dom/client";
import { Gallery } from "./gallery";
import { registry } from "./registry";
import "./tokens.css";
import { BrowserCaptureProvider } from "./registry/capture";

createRoot(document.getElementById("root")!).render(<BrowserCaptureProvider registry={registry} enabled={import.meta.env.VITE_GALLERY_CAPTURE_ENABLED === "true"}><Gallery registry={registry} /></BrowserCaptureProvider>);
