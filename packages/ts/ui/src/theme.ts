import type { ThemeConfig } from "antd";

export const gridCrewTheme: ThemeConfig = {
  token: {
    colorPrimary: "#1677d2",
    colorInfo: "#1677d2",
    colorSuccess: "#16865a",
    colorWarning: "#b76e00",
    colorError: "#c53b36",
    borderRadius: 8,
    colorBgLayout: "#f4f7fa",
    colorBgContainer: "#ffffff",
    colorText: "#17233c",
    colorTextSecondary: "#617088",
    colorBorderSecondary: "#e6ebf1",
    boxShadowSecondary: "0 10px 32px rgba(23, 35, 60, 0.08)",
    fontFamily: 'Inter, "PingFang SC", "Microsoft YaHei", sans-serif',
  },
  components: {
    Button: {
      controlHeight: 40,
      primaryShadow: "none",
    },
    Card: {
      boxShadowTertiary: "0 4px 20px rgba(23, 35, 60, 0.06)",
    },
  },
};
