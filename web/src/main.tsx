import "./lib/polyfill";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Landing } from "./routes/Landing";
import { AppPage } from "./routes/App";
import { GuidePage } from "./routes/Guide";
import { ReceiptPage } from "./routes/Receipt";
import { LinkWalletPage } from "./routes/LinkWallet";
import { AppToaster } from "./lib/notify";
import "./index.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/app" element={<AppPage />} />
        <Route path="/app/*" element={<AppPage />} />
        <Route path="/guide" element={<GuidePage />} />
        <Route path="/guide/:page" element={<GuidePage />} />
        <Route path="/r/:id" element={<ReceiptPage />} />
        <Route path="/link" element={<LinkWalletPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
    <AppToaster />
  </StrictMode>,
);
