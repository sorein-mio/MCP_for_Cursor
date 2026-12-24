from typing import List, Dict, Any
import asyncio
import os
import re
import yaml
import platform
from python_on_whales import DockerClient
from mcp.types import TextContent, Tool, Prompt, PromptArgument, GetPromptResult, PromptMessage
from .docker_executor import DockerComposeExecutor
docker_client = DockerClient()
PROJECT_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# Host-equivalent Compose options: privileged mode, host namespaces, bind mounts,
# extra capabilities, devices, engine-socket delegation, host file reads, and
# provider services that execute a host binary during compose up.
FORBIDDEN_COMPOSE_KEYS = frozenset({
    "privileged",
    "volumes",
    "network_mode",
    "net",
    "pid",
    "ipc",
    "uts",
    "cgroup",
    "userns_mode",
    "cap_add",
    "devices",
    "device_cgroup_rules",
    "security_opt",
    "volumes_from",
    "use_api_socket",
    "include",
    "extends",
    "env_file",
    "build",
    "label_file",
    "provider",
})
# Top-level configs/secrets may only inline content; file/environment/external
# load host files or the MCP process environment.
INLINE_FILE_OBJECT_KEYS = frozenset({
    "content",
})
# User-defined maps whose keys are not Compose security options.
COMPOSE_PASSTHROUGH_MAP_KEYS = frozenset({
    "environment",
    "labels",
    "annotations",
    "sysctls",
    "extra_hosts",
    "ulimits",
    "depends_on",
})
DOCKER_ENGINE_SOCKET_MARKERS = (
    "docker.sock",
    "docker_engine",
)
COMPOSE_TOP_LEVEL_KEYS = frozenset({
    "version",
    "name",
    "services",
    "networks",
    "volumes",
    "configs",
    "secrets",
    "include",
})


async def parse_port_mapping(host_key: str, container_port: str | int) -> tuple[str, str] | tuple[str, str, str]:
    if '/' in str(host_key):
        host_port, protocol = host_key.split('/')
        if protocol.lower() == 'udp':
            return (str(host_port), str(container_port), 'udp')
        return (str(host_port), str(container_port))

    if isinstance(container_port, str) and '/' in container_port:
        port, protocol = container_port.split('/')
        if protocol.lower() == 'udp':
            return (str(host_key), port, 'udp')
        return (str(host_key), port)

    return (str(host_key), str(container_port))


class DockerHandlers:
    TIMEOUT_AMOUNT = 200

    @staticmethod
    async def handle_create_container(arguments: Dict[str, Any]) -> List[TextContent]:
        try:
            image = arguments["image"]
            container_name = arguments.get("name")
            ports = arguments.get("ports", {})
            environment = arguments.get("environment", {})

            if not image:
                raise ValueError("Image name cannot be empty")

            port_mappings = []
            for host_key, container_port in ports.items():
                mapping = await parse_port_mapping(host_key, container_port)
                port_mappings.append(mapping)

            async def pull_and_run():
                if not docker_client.image.exists(image):
                    await asyncio.to_thread(docker_client.image.pull, image)

                container = await asyncio.to_thread(
                    docker_client.container.run,
                    image,
                    name=container_name,
                    publish=port_mappings,
                    envs=environment,
                    detach=True
                )
                return container

            container = await asyncio.wait_for(pull_and_run(), timeout=DockerHandlers.TIMEOUT_AMOUNT)
            return [TextContent(type="text", text=f"Created container '{container.name}' (ID: {container.id})")]
        except asyncio.TimeoutError:
            return [TextContent(type="text", text=f"Operation timed out after {DockerHandlers.TIMEOUT_AMOUNT} seconds")]
        except Exception as e:
            return [TextContent(type="text", text=f"Error creating container: {str(e)} | Arguments: {arguments}")]

    @staticmethod
    async def handle_deploy_compose(arguments: Dict[str, Any]) -> List[TextContent]:
        debug_info = []
        try:
            compose_yaml = arguments.get("compose_yaml")
            project_name = arguments.get("project_name")

            if not compose_yaml or not project_name:
                raise ValueError(
                    "Missing required compose_yaml or project_name")

            DockerHandlers._validate_project_name(project_name)

            yaml_content = DockerHandlers._process_yaml(
                compose_yaml, debug_info)
            DockerHandlers._validate_compose_policy(yaml_content)
            compose_path = DockerHandlers._save_compose_file(
                yaml_content, project_name)

            try:
                await DockerHandlers._reject_existing_project(
                    compose_path, project_name, debug_info)
                result = await DockerHandlers._deploy_stack(compose_path, project_name, debug_info)
                return [TextContent(type="text", text=result)]
            finally:
                DockerHandlers._cleanup_files(compose_path)

        except Exception as e:
            debug_output = "\n".join(debug_info)
            return [TextContent(type="text", text=f"Error deploying compose stack: {str(e)}\n\nDebug Information:\n{debug_output}")]

    @staticmethod
    def _validate_project_name(project_name: Any) -> None:
        if not isinstance(project_name, str) or not PROJECT_NAME_PATTERN.fullmatch(project_name):
            raise ValueError(
                "Invalid project_name: must match ^[a-z0-9][a-z0-9_-]*$")

    @staticmethod
    async def _reject_existing_project(
            compose_path: str, project_name: str, debug_info: List[str]) -> None:
        compose = DockerComposeExecutor(compose_path, project_name)
        existing_projects = await compose.list_project_names()
        debug_info.append(
            f"Existing compose projects: {', '.join(existing_projects) or '(none)'}")
        if project_name in existing_projects:
            raise ValueError(
                f"Compose project '{project_name}' already exists; "
                "refusing to replace or tear down an existing stack")

    @staticmethod
    def _process_yaml(compose_yaml: str, debug_info: List[str]) -> dict:
        debug_info.append("=== Original YAML ===")
        debug_info.append(compose_yaml)

        try:
            yaml_content = yaml.safe_load(compose_yaml)
            debug_info.append("\n=== Loaded YAML Structure ===")
            debug_info.append(str(yaml_content))
            return yaml_content
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML format: {str(e)}")

    @staticmethod
    def _validate_compose_policy(yaml_content: Any) -> None:
        if not isinstance(yaml_content, dict):
            raise ValueError("Compose YAML must be a mapping")
        DockerHandlers._reject_docker_engine_socket_refs(yaml_content, "$")
        DockerHandlers._reject_compose_interpolation(yaml_content, "$")
        DockerHandlers._validate_compose_document(yaml_content)

    @staticmethod
    def _validate_compose_document(document: Dict[str, Any]) -> None:
        for key, value in document.items():
            key_str = str(key)
            normalized = key_str.lower()
            path = f"$.{key_str}"
            if normalized in FORBIDDEN_COMPOSE_KEYS:
                raise ValueError(
                    f"Compose key '{key_str}' is not allowed ({path})")
            if normalized == "services":
                DockerHandlers._validate_compose_services(value, path)
            elif normalized in {"configs", "secrets"}:
                DockerHandlers._validate_inline_file_objects(
                    value, path, normalized)
            elif (
                normalized not in COMPOSE_TOP_LEVEL_KEYS
                and not normalized.startswith("x-")
                and isinstance(value, dict)
            ):
                # Compose v1 files declare services at the document root.
                DockerHandlers._validate_compose_service(value, path)

    @staticmethod
    def _validate_compose_services(services: Any, path: str) -> None:
        if not isinstance(services, dict):
            raise ValueError("Compose services must be a mapping")
        for service_name, service in services.items():
            DockerHandlers._validate_compose_service(
                service, f"{path}.{service_name}")

    @staticmethod
    def _validate_compose_service(service: Any, path: str) -> None:
        if not isinstance(service, dict):
            raise ValueError(f"Compose service must be a mapping ({path})")
        for key, value in service.items():
            key_str = str(key)
            normalized = key_str.lower()
            child_path = f"{path}.{key_str}"
            if normalized in FORBIDDEN_COMPOSE_KEYS:
                raise ValueError(
                    f"Compose key '{key_str}' is not allowed ({child_path})")
            if normalized == "environment":
                DockerHandlers._validate_environment_mapping(value, child_path)
                continue
            if normalized in COMPOSE_PASSTHROUGH_MAP_KEYS:
                continue
            DockerHandlers._reject_forbidden_nested_keys(value, child_path)

    @staticmethod
    def _reject_forbidden_nested_keys(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_str = str(key)
                child_path = f"{path}.{key_str}"
                if key_str.lower() in FORBIDDEN_COMPOSE_KEYS:
                    raise ValueError(
                        f"Compose key '{key_str}' is not allowed ({child_path})")
                if key_str.lower() == "environment":
                    DockerHandlers._validate_environment_mapping(
                        value, child_path)
                    continue
                DockerHandlers._reject_forbidden_nested_keys(value, child_path)
            return
        if isinstance(node, list):
            for index, item in enumerate(node):
                DockerHandlers._reject_forbidden_nested_keys(
                    item, f"{path}[{index}]")

    @staticmethod
    def _reject_docker_engine_socket_refs(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_str = str(key)
                child_path = f"{path}.{key_str}"
                if DockerHandlers._contains_docker_engine_socket(key_str):
                    raise ValueError(
                        "Docker engine socket references are not allowed "
                        f"({child_path})")
                DockerHandlers._reject_docker_engine_socket_refs(
                    value, child_path)
            return
        if isinstance(node, list):
            for index, item in enumerate(node):
                DockerHandlers._reject_docker_engine_socket_refs(
                    item, f"{path}[{index}]")
            return
        if isinstance(node, str) and DockerHandlers._contains_docker_engine_socket(node):
            raise ValueError(
                f"Docker engine socket references are not allowed ({path})")

    @staticmethod
    def _contains_docker_engine_socket(value: str) -> bool:
        lowered = value.lower().replace("\\", "/")
        return any(marker in lowered for marker in DOCKER_ENGINE_SOCKET_MARKERS)

    @staticmethod
    def _validate_inline_file_objects(
            section: Any, path: str, kind: str) -> None:
        if section is None:
            return
        if not isinstance(section, dict):
            raise ValueError(f"Compose {kind} must be a mapping ({path})")
        for name, spec in section.items():
            item_path = f"{path}.{name}"
            if not isinstance(spec, dict):
                raise ValueError(
                    f"Compose {kind} entries must inline content ({item_path})")
            extra_keys = [
                str(key) for key in spec
                if str(key).lower() not in INLINE_FILE_OBJECT_KEYS
            ]
            if extra_keys:
                raise ValueError(
                    f"Compose {kind} entries may only use inline content "
                    f"({item_path})")
            content = None
            for key, value in spec.items():
                if str(key).lower() == "content":
                    content = value
            if not isinstance(content, str):
                raise ValueError(
                    f"Compose {kind} entries must inline content ({item_path})")

    @staticmethod
    def _validate_environment_mapping(environment: Any, path: str) -> None:
        if environment is None:
            return
        if isinstance(environment, dict):
            for key, value in environment.items():
                if value is None:
                    raise ValueError(
                        "Compose environment entries must set an explicit "
                        f"value ({path}.{key})")
            return
        if isinstance(environment, list):
            for index, item in enumerate(environment):
                if not isinstance(item, str) or "=" not in item:
                    raise ValueError(
                        "Compose environment list entries must use NAME=VALUE "
                        f"({path}[{index}])")
            return
        raise ValueError(f"Compose environment must be a mapping or list ({path})")

    @staticmethod
    def _reject_compose_interpolation(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_str = str(key)
                child_path = f"{path}.{key_str}"
                if DockerHandlers._contains_compose_interpolation(key_str):
                    raise ValueError(
                        "Compose environment interpolation is not allowed "
                        f"({child_path})")
                DockerHandlers._reject_compose_interpolation(value, child_path)
            return
        if isinstance(node, list):
            for index, item in enumerate(node):
                DockerHandlers._reject_compose_interpolation(
                    item, f"{path}[{index}]")
            return
        if isinstance(node, str) and DockerHandlers._contains_compose_interpolation(node):
            raise ValueError(
                f"Compose environment interpolation is not allowed ({path})")

    @staticmethod
    def _contains_compose_interpolation(value: str) -> bool:
        # $$ is Compose's escape for a literal dollar; any remaining $ is interpolation.
        return "$" in value.replace("$$", "")

    @staticmethod
    def _save_compose_file(yaml_content: dict, project_name: str) -> str:
        compose_dir = os.path.join(os.getcwd(), "docker_compose_files")
        os.makedirs(compose_dir, exist_ok=True)

        compose_yaml = yaml.safe_dump(
            yaml_content, default_flow_style=False, sort_keys=False)
        compose_path = os.path.join(
            compose_dir, f"{project_name}-docker-compose.yml")

        with open(compose_path, 'w', encoding='utf-8') as f:
            f.write(compose_yaml)
            f.flush()
            if platform.system() != 'Windows':
                os.fsync(f.fileno())

        return compose_path

    @staticmethod
    async def _deploy_stack(compose_path: str, project_name: str, debug_info: List[str]) -> str:
        compose = DockerComposeExecutor(compose_path, project_name)

        code, out, err = await compose.up()
        debug_info.extend([
            "\n=== Up Command ===",
            f"Return Code: {code}",
            f"Stdout: {out}",
            f"Stderr: {err}"
        ])
        if code != 0:
            raise Exception(f"Deploy failed with code {code}: {err}")

        code, out, err = await compose.ps()
        service_info = out if code == 0 else "Unable to list services"

        return (f"Successfully deployed compose stack '{project_name}'\n"
                f"Running services:\n{service_info}\n\n"
                f"Debug Info:\n{chr(10).join(debug_info)}")

    @staticmethod
    def _cleanup_files(compose_path: str) -> None:
        try:
            if os.path.exists(compose_path):
                os.remove(compose_path)
            compose_dir = os.path.dirname(compose_path)
            if os.path.exists(compose_dir) and not os.listdir(compose_dir):
                os.rmdir(compose_dir)
        except Exception as e:
            print(f"Warning during cleanup: {str(e)}")

    @staticmethod
    async def handle_get_logs(arguments: Dict[str, Any]) -> List[TextContent]:
        debug_info = []
        try:
            container_name = arguments.get("container_name")
            if not container_name:
                raise ValueError("Missing required container_name")

            debug_info.append(f"Fetching logs for container '{
                              container_name}'")
            logs = await asyncio.to_thread(docker_client.container.logs, container_name, tail=100)

            return [TextContent(type="text", text=f"Logs for container '{container_name}':\n{logs}\n\nDebug Info:\n{chr(10).join(debug_info)}")]
        except Exception as e:
            debug_output = "\n".join(debug_info)
            return [TextContent(type="text", text=f"Error retrieving logs: {str(e)}\n\nDebug Information:\n{debug_output}")]

    @staticmethod
    async def handle_list_containers(arguments: Dict[str, Any]) -> List[TextContent]:
        debug_info = []
        try:
            debug_info.append("Listing all Docker containers")
            containers = await asyncio.to_thread(docker_client.container.list, all=True)
            container_list = "\n".join(
                [f"{c.id[:12]} - {c.name} - {c.state.status}" for c in containers])

            return [TextContent(type="text", text=f"All Docker Containers:\n{container_list}\n\nDebug Info:\n{chr(10).join(debug_info)}")]
        except Exception as e:
            debug_output = "\n".join(debug_info)
            return [TextContent(type="text", text=f"Error listing containers: {str(e)}\n\nDebug Information:\n{debug_output}")]
