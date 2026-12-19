import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import { DesktopIpcBootProbe } from "./desktop/DesktopIpcBootProbe";
import "./styles.css";
import "./styles/tokens.css";
import "./styles/shell-and-home.css";
import "./styles/live-meeting.css";
import "./styles/review-workspace.css";
import "./styles/dialogs-and-capabilities.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <DesktopIpcBootProbe />
    <App />
  </StrictMode>,
);
