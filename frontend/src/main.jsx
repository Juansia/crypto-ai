import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import AdjudicationPage from "./AdjudicationPage.jsx";
import App from "./App.jsx";
import LabelPage from "./LabelPage.jsx";
import "./index.css";

function Root() {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const changed = () => setHash(window.location.hash);
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  const [page] = hash.split("?");
  if (page === "#adjudicate") return <AdjudicationPage key={hash} />;
  const reviewer = /^#label-([AB])$/.exec(page)?.[1];
  return reviewer ? <LabelPage key={hash} reviewer={reviewer} /> : <App />;
}

createRoot(document.getElementById("root")).render(<Root />);
