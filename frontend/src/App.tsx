import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { CredentialsPage } from "./pages/CredentialsPage";
import { DeviceDetailPage } from "./pages/DeviceDetailPage";
import { DevicesPage } from "./pages/DevicesPage";
import { FirmwarePage } from "./pages/FirmwarePage";
import { LoginPage } from "./pages/LoginPage";

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<Layout />}>
        <Route path="/devices" element={<DevicesPage />} />
        <Route path="/devices/:id" element={<DeviceDetailPage />} />
        <Route path="/firmware" element={<FirmwarePage />} />
        <Route path="/credentials" element={<CredentialsPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/devices" replace />} />
    </Routes>
  );
}
