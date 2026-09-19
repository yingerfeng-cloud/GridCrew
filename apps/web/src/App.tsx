import { gridCrewTheme } from "@gridcrew/ui";
import { App as AntApp, ConfigProvider, Result } from "antd";
import { BrowserRouter, Route, Routes } from "react-router";

export function App() {
  return (
    <ConfigProvider theme={gridCrewTheme}>
      <AntApp>
        <BrowserRouter>
          <Routes>
            <Route
              path="/"
              element={<Result status="info" title="GridCrew M0" subTitle="工程骨架正在建设" />}
            />
            <Route path="*" element={<Result status="404" title="页面不存在" />} />
          </Routes>
        </BrowserRouter>
      </AntApp>
    </ConfigProvider>
  );
}
