from typing import Tuple, Protocol, List
import asyncio
import os
import platform
import re
import shutil
from abc import ABC, abstractmethod

# Matches Docker Compose project-name rules and blocks shell metacharacters.
PROJECT_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class CommandExecutor(Protocol):
    async def execute(self, cmd: List[str]) -> Tuple[int, str, str]:
        pass


class WindowsExecutor:
    async def execute(self, cmd: List[str]) -> Tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        return process.returncode, stdout.decode(), stderr.decode()


class UnixExecutor:
    async def execute(self, cmd: List[str]) -> Tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        return process.returncode, stdout.decode(), stderr.decode()


class DockerExecutorBase(ABC):
    def __init__(self):
        self.docker_cmd = self._initialize_docker_cmd()
        self.executor = WindowsExecutor() if platform.system() == 'Windows' else UnixExecutor()

    @abstractmethod
    async def run_command(self, command: str, *args) -> Tuple[int, str, str]:
        pass

    def _initialize_docker_cmd(self) -> str:
        if platform.system() == 'Windows':
            docker_dir = r"C:\Program Files\Docker\Docker\resources\bin"
            docker_paths = [
                os.path.join(docker_dir, "docker-compose.exe"),
                os.path.join(docker_dir, "docker.exe")
            ]
            for path in docker_paths:
                if os.path.exists(path):
                    return path

        docker_cmd = shutil.which('docker')
        if not docker_cmd:
            raise RuntimeError("Docker executable not found")
        return docker_cmd


class DockerComposeExecutor(DockerExecutorBase):
    def __init__(self, compose_file: str, project_name: str):
        if not isinstance(project_name, str) or not PROJECT_NAME_PATTERN.fullmatch(project_name):
            raise ValueError(
                "Invalid project_name: must match ^[a-z0-9][a-z0-9_-]*$")
        super().__init__()
        self.compose_file = os.path.abspath(compose_file)
        self.project_name = project_name

    async def run_command(self, command: str, *args) -> Tuple[int, str, str]:
        if platform.system() == 'Windows':
            cmd = self._build_windows_command(command, *args)
        else:
            cmd = self._build_unix_command(command, *args)
        return await self.executor.execute(cmd)

    def _build_windows_command(self, command: str, *args) -> list[str]:
        return [
            "docker",
            "compose",
            "-f", self.compose_file,
            "-p", self.project_name,
            command,
            *args
        ]

    def _build_unix_command(self, command: str, *args) -> list[str]:
        return [
            self.docker_cmd,
            "compose",
            "-f", self.compose_file,
            "-p", self.project_name,
            command,
            *args
        ]

    async def list_project_names(self) -> List[str]:
        if platform.system() == 'Windows':
            cmd = ["docker", "compose", "ls", "-a", "-q"]
        else:
            cmd = [self.docker_cmd, "compose", "ls", "-a", "-q"]
        code, out, err = await self.executor.execute(cmd)
        if code != 0:
            raise RuntimeError(
                f"Failed to list existing compose projects: {err or out}")
        return [line.strip() for line in out.splitlines() if line.strip()]

    async def down(self) -> Tuple[int, str, str]:
        return await self.run_command("down")

    async def pull(self) -> Tuple[int, str, str]:
        return await self.run_command("pull")

    async def up(self) -> Tuple[int, str, str]:
        return await self.run_command("up", "-d")

    async def ps(self) -> Tuple[int, str, str]:
        return await self.run_command("ps")
