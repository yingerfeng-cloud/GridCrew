import { Button, Result } from "antd";
import { Link } from "react-router";

export function NotFoundPage() {
  return (
    <Result
      status="404"
      title="页面不存在"
      subTitle="请返回员工工作台或检查访问地址。"
      extra={
        <Link to="/account">
          <Button type="primary">返回员工工作台</Button>
        </Link>
      }
    />
  );
}
