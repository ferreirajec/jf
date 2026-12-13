import { useQuery } from "@tanstack/react-query";
import { NavLink, Navigate, Outlet, useLocation } from "react-router-dom";
import { api } from "../services/api";
import { useAuth } from "../store/auth";
import { navBadge } from "../utils/alerts";
import { canReadAudit } from "../utils/roles";

export function Layout() {
  const { accessToken, logout } = useAuth();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, enabled: !!accessToken });
  const jobs = useQuery({
    queryKey: ["jobs", "summary"],
    queryFn: api.jobSummary,
    enabled: !!accessToken,
    refetchInterval: 30_000,
  });
  const awaiting = jobs.data?.awaiting_my_approval ?? 0;
  const alerts = useQuery({
    queryKey: ["alerts", "summary"],
    queryFn: api.alertSummary,
    enabled: !!accessToken,
    refetchInterval: 60_000,
  });
  const badge = navBadge(alerts.data);
  // The map uses the whole width of the window.
  const wide = useLocation().pathname.startsWith("/topology");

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
            <NavLink to="/topology" className={({ isActive }) => (isActive ? "underline" : "")}>
              Topology
            </NavLink>
            <NavLink to="/firmware" className={({ isActive }) => (isActive ? "underline" : "")}>
              Firmware
            </NavLink>
            <NavLink to="/storage" className={({ isActive }) => (isActive ? "underline" : "")}>
              Storage
            </NavLink>
            <NavLink to="/san" className={({ isActive }) => (isActive ? "underline" : "")}>
              SAN
            </NavLink>
            <NavLink to="/jobs" className={({ isActive }) => (isActive ? "underline" : "")}>
              Jobs
              {awaiting > 0 && (
                <span
                  className="ml-1 rounded-full bg-amber-400 px-1.5 text-xs font-semibold text-slate-900"
                  title={`${awaiting} waiting for your approval`}
                >
                  {awaiting}
                </span>
              )}
            </NavLink>
            <NavLink to="/alerts" className={({ isActive }) => (isActive ? "underline" : "")}>
              Alerts
              {badge && (
                <span
                  className={`ml-1 rounded-full px-1.5 text-xs font-semibold ${
                    badge.severity === "critical" ? "bg-red-500 text-white" : "bg-amber-400 text-slate-900"
                  }`}
                  title={`${badge.count} active ${badge.severity} alert(s)`}
                >
                  {badge.count}
                </span>
              )}
            </NavLink>
            <NavLink to="/credentials" className={({ isActive }) => (isActive ? "underline" : "")}>
              Credentials
            </NavLink>
            {canReadAudit(me.data?.role) && (
              <NavLink to="/audit" className={({ isActive }) => (isActive ? "underline" : "")}>
                Audit
              </NavLink>
            )}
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
      <main className={wide ? "p-4" : "mx-auto max-w-6xl p-6"}>
        <Outlet />
      </main>
    </div>
  );
}
