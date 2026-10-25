import { gridCrewTheme } from "@gridcrew/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { App as AntApp, ConfigProvider } from "antd";
import { useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";

import { ErrorBoundary } from "./ErrorBoundary";
import { AccountPage } from "./AccountPage";
import { HealthPage } from "./HealthPage";
import { NotFoundPage } from "./NotFoundPage";
import "./styles.css";

function createQueryClient() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: 5_000 },
      mutations: { retry: false },
    },
  });
  // Another page can rotate this session's CSRF even while our cache is fresh.
  client.setQueryDefaults(["current-principal"], { refetchOnWindowFocus: "always" });
  return client;
}

export function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <ConfigProvider theme={gridCrewTheme}>
      <AntApp>
        <QueryClientProvider client={queryClient}>
          <ErrorBoundary>
            <BrowserRouter>
              <a className="skip-link" href="#main-content">
                跳到主要内容
              </a>
              <div className="app-shell">
                <header className="app-header">
                  <div className="brand" aria-label="GridCrew">
                    <span className="brand__mark" aria-hidden="true">
                      GC
                    </span>
                    <span>GridCrew</span>
                  </div>
                  <span className="header-meta">电力行业数字员工协作平台 · M1</span>
                </header>
                <Routes>
                  <Route path="/" element={<Navigate replace to="/account" />} />
                  <Route path="/account" element={<AccountPage />} />
                  <Route path="/health" element={<HealthPage />} />
                  <Route path="*" element={<NotFoundPage />} />
                </Routes>
              </div>
            </BrowserRouter>
          </ErrorBoundary>
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  );
}
