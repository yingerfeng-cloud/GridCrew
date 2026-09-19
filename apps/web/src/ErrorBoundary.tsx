import { Button, Result } from "antd";
import type { ErrorInfo, ReactNode } from "react";
import { Component } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  failed: boolean;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("GridCrew web render failure", error.name, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.failed) {
      return (
        <Result
          status="error"
          title="页面暂时无法显示"
          subTitle="请刷新页面重试；若问题持续，请保留当前时间并联系平台维护人员。"
          extra={<Button onClick={() => window.location.reload()}>刷新页面</Button>}
        />
      );
    }
    return this.props.children;
  }
}
