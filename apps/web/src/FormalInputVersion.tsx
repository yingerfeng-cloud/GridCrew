import { useQuery } from "@tanstack/react-query";
import { Alert, Select, Space } from "antd";
import { useEffect, useState } from "react";
import { listArtifactVersions } from "./api";
import type { loadFormalResources, InputReference } from "./formalTaskApi";

type Resources = Awaited<ReturnType<typeof loadFormalResources>>;

export function InputVersion({
  label,
  artifacts,
  value,
  onChange,
  disabled,
  identity,
}: {
  label: string;
  artifacts: Resources["artifacts"];
  value: InputReference | undefined;
  onChange: (value: InputReference | undefined) => void;
  disabled: boolean;
  identity: string;
}) {
  const [artifactId, setArtifactId] = useState(value?.artifact_id);
  const versions = useQuery({
    queryKey: ["formal-input-versions", identity, artifactId],
    queryFn: () => listArtifactVersions(artifactId!),
    enabled: !!artifactId,
    refetchOnWindowFocus: "always",
  });
  const current =
    !versions.isFetching && !versions.isError
      ? versions.data?.items.filter(
          (v) =>
            v.storage_status === "available" &&
            v.size_bytes <= 65536 &&
            ["not_scanned", "clean"].includes(v.scan_status),
        )
      : [];
  useEffect(() => {
    if (
      value &&
      (versions.isError ||
        (versions.isSuccess &&
          !versions.data.items.some(
            (v) =>
              v.version === value.artifact_version &&
              v.checksum === value.checksum &&
              v.storage_status === "available" &&
              v.size_bytes <= 65536 &&
              ["not_scanned", "clean"].includes(v.scan_status),
          )))
    )
      onChange(undefined);
  }, [value, versions.isError, versions.isSuccess, versions.data, onChange]);
  return (
    <Space orientation="vertical" className="form-stack">
      <Select
        aria-label={`${label}成果`}
        placeholder={`选择${label}`}
        disabled={disabled}
        value={artifactId}
        options={artifacts.map((a) => ({ value: a.id, label: `${a.title} · ${a.business_key}` }))}
        onChange={(id) => {
          setArtifactId(id);
          onChange(undefined);
        }}
      />
      <Select
        aria-label={`${label}版本`}
        placeholder="明确选择可用版本"
        disabled={disabled || versions.isFetching}
        value={
          current?.some((v) => v.version === value?.artifact_version)
            ? value?.artifact_version
            : undefined
        }
        options={current?.map((v) => ({
          value: v.version,
          label: `版本 ${v.version} · ${v.checksum.slice(0, 12)}`,
        }))}
        onChange={(version) => {
          const selected = current?.find((v) => v.version === version);
          if (artifactId && selected)
            onChange({
              artifact_id: artifactId,
              artifact_version: version,
              checksum: selected.checksum,
            });
        }}
      />
      {versions.isError ? <Alert type="error" title={versions.error.message} /> : null}
    </Space>
  );
}
