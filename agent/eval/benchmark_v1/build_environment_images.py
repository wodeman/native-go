"""只构建不可变 Benchmark 服务镜像；复制源码构建，不写 Production target。"""

import argparse
from hashlib import sha256
import io
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

from .environment import LocalDocker, dump, workspace_source_hashes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-source", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--docker-socket", required=True)
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=False)
    runtime_source = Path(__file__).resolve().parents[2]
    docker = LocalDocker(args.docker_socket)
    workspace = args.root / "workspace"
    source_hashes = workspace_source_hashes(args.workspace_source)
    for relative, expected in source_hashes.items():
        destination = workspace / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(args.workspace_source / relative, destination)
        if sha256(destination.read_bytes()).hexdigest() != expected:
            raise RuntimeError(f"Workspace source changed while copying {relative}")
    workspace_digest = sha256(json.dumps(source_hashes, sort_keys=True).encode()).hexdigest()

    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all", "--", "native_agent", "pyproject.toml"], cwd=runtime_source).strip():
        raise RuntimeError("Runtime build requires a clean tracked checkout")
    runtime_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=runtime_source, text=True).strip()
    runtime = args.root / "runtime"
    runtime.mkdir()
    archive = subprocess.check_output(["git", "archive", runtime_commit], cwd=runtime_source)
    with tarfile.open(fileobj=io.BytesIO(archive)) as data:
        data.extractall(runtime, filter="data")
    metadata = {
        "workspace": {"commit": workspace_digest, "source_hashes": source_hashes, "backend": "go"},
        "runtime": {"commit": runtime_commit, "source_archive_sha256": sha256(archive).hexdigest()},
    }
    workspace_tag = "native-go-b1b-workspace-go:" + workspace_digest[:12]
    docker.run(["build", "--tag", workspace_tag, str(workspace)], timeout=600)
    # 使用已存在的 Python 基础镜像；安装软件依赖，不调用任何模型服务。
    dependencies = " ".join(f"{name}=={version(name)}" for name in
                            ["fastapi", "uvicorn", "openai", "python-dotenv", "httpx", "pydantic"])
    metadata["runtime"]["dependencies"] = dependencies.split()
    (runtime / "Dockerfile.benchmark").write_text('''FROM docker.xuanyuan.run/library/python:3.12-slim
WORKDIR /opt/native_agent
COPY pyproject.toml ./
RUN pip install --no-cache-dir ''' + dependencies + '''
COPY native_agent ./native_agent
ENV PYTHONPATH=/opt/native_agent
''')
    # 明确排除凭证、Runtime 状态与评测产物，不复制整个仓库进镜像。
    (runtime / ".dockerignore").write_text('*\n!pyproject.toml\n!native_agent/\n!native_agent/**\n!Dockerfile.benchmark\n')
    runtime_tag = "native-go-b1b-runtime:" + metadata["runtime"]["commit"][:12]
    docker.run(["build", "--file", str(runtime / "Dockerfile.benchmark"), "--tag", runtime_tag, str(runtime)], timeout=300)
    for name, tag in [("workspace", workspace_tag), ("runtime", runtime_tag)]:
        metadata[name]["image"] = tag
        metadata[name]["image_id"] = json.loads(docker.run(["image", "inspect", tag]))[0]["Id"]
    dump(args.root / "build-metadata.json", metadata)
    print(json.dumps(metadata))


if __name__ == "__main__":
    main()
