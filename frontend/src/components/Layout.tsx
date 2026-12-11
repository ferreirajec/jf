import { useQuery } from "@tanstack/react-query";
import { NavLink, Navigate, Outlet } from "react-router-dom";
import { api } from "../services/api";
import { useAuth } from "../store/auth";

export function Layout() {
  const { accessToken, logout } = useAuth();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, enabled: !!accessToken });

  if (!accessToken) return <Navigate to="/login" replace />;

  return (
    <div className="min-h-screen">
      <header className="flex items-center justify-between bg-slate-900 px-6 py-3 text-white">
        <div className="flex items-center gap-6">
          <span className="font-semibold">DataCenter Manager</span>
          <nav className="flex gap-4 text-sm">
            <NavLink to="/devices" className={({ isActive }) => (isActive ? "underline" : "")}>
              Devices
            </NavLink>
            <NavLink to="/firmware" className={({ isActive }) => (isActive ? "underline" : "")}>
              Firmware
            </NavLink>
            <NavLink to="/credentials" className={({ isActive }) => (isActive ? "underline" : "")}>
              Credentials
            </NavLink>
          </nav>
        </div>
        <div className="flex items-center gap-4 text-sm">
          {me.data && (
            <span>
              {me.data.username} <span className="text-slate-400">({me.data.role})</span>
            </span>
          )}
          <button onClick={logout} className="rounded bg-slate-700 px-3 py-1 hover:bg-slate-600">
            Logout
          </button>
        </div>
      </header>
      <main className="mx-auto max-w-6xl p-6">
        <Outlet />
      </main>
    </div>
  );
}
