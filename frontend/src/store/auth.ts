import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { TokenPair } from "../types/api";

interface AuthState {
  accessToken: string | null;
  refreshToken: string | null;
  setTokens: (tokens: TokenPair) => void;
  logout: () => void;
}

export const useAuth = create<AuthState>()(
  persist(
    (set) => ({
      accessToken: null,
      refreshToken: null,
      setTokens: (t) => set({ accessToken: t.access_token, refreshToken: t.refresh_token }),
      logout: () => set({ accessToken: null, refreshToken: null }),
    }),
    { name: "dcm-auth" },
  ),
);
