import ReactDOM from "react-dom/client";
import { App } from "./App";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("missing #root");
ReactDOM.createRoot(root).render(<App />);

// Dismiss the boot splash once React has committed its first frame.
const notifyReady = () => {
  (window as unknown as { __partnerReady?: () => void }).__partnerReady?.();
};
requestAnimationFrame(() => requestAnimationFrame(notifyReady));
