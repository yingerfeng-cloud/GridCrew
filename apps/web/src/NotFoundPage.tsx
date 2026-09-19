import { Button, Result } from "antd";
import { Link } from "react-router";

export function NotFoundPage() {
  return (
    <Result
      status="404"
      title="页面不存在"
      subTitle="当前 M0 只提供平台健康工作台。"
      extra={
        <Link to="/health">
          <Button type="primary">返回健康工作台</Button>
        </Link>
      }
    />
  );
}
