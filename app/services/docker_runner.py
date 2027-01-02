import asyncio
import os
from dataclasses import dataclass
from typing import TypedDict

from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from requests.exceptions import ConnectionError, Timeout

import docker


class DockerExecuationResult(TypedDict):
    exit_code: int
    passed: bool
    stdout: str
    stderr: str
    timed_out: bool
    oom_killed: bool
   
@dataclass(frozen=True)        
class DockerSandboxConfig:
    image: str = "autosre-sandbox:latest"
    mem_limit: str = "256m"
    cpu_quota_cores: float = 1.0
    pids_limit: int = 100
    timeout_sec: float = 20.0
    
class DockerSandboxRunner:
    def __init__(self, config: DockerSandboxConfig | None = None) -> None:
        self.config = config or DockerSandboxConfig()
        try:
            self.client = docker.from_env()
        except DockerException as exc:
            raise RuntimeError(
                f"Failed to connect to Docker deamon : {exc}. Ensure Docker is running"
            ) from exc
            
    async def run_pytest_sandbox(
        self,
        repo_path: str,
        target_test_file: str | None = None
    ) -> DockerExecuationResult :
        normalized_repo_path = os.path.abspath(repo_path)
        if not os.path.isdir(normalized_repo_path):
            return {
                "exit_code": -1,
                "passed": False,
                "stdout": "",
                "stderr": f"Provided repository path does not exist: {normalized_repo_path}",
                "timed_out": False,
                "oom_killed": False
            }
            
        return await asyncio.to_thread(
            self._execute_cantainer_sync,
            normalized_repo_path,
            target_test_file
        )
        
    def _execute_cantainer_sync(
        self,
        host_repo_path: str,
        target_test_file: str | None = None
    )-> DockerExecuationResult:
        cmd = ["pytest", "--tb=short", "-v", "-p", "no:cacheprovider"]
        if target_test_file:
            cmd.append(target_test_file)
            
        volumes : dict[str, dict[str, str]] = {
            host_repo_path: {"bind": "/app", "mode" : "ro"}
        }
        tmpfs_mounts: dict[str, str] = {
            "/tmp": "rw,noexec,nosuid,size=64m",
        }
        container : Container | None = None
        timed_out = False
        oom_killed  = False
        
        try:
            cpu_period = 100000
            cpu_quota = int(self.config.cpu_quota_cores * cpu_period)
            
            container =  self.client.containers.create(
                image=self.config.image,
                command=cmd,
                environment={"PYTHONPATH": "."},
                network_mode="none",
                mem_limit=self.config.mem_limit,
                memswap_limit=self.config.mem_limit,
                cpu_period=cpu_period,
                cpu_quota=cpu_quota,
                pids_limit=self.config.pids_limit,
                volumes=volumes,
                tmpfs=tmpfs_mounts,
                working_dir="/app",
                user="10001:10001",
                security_opt=["no-new-privileges:true"],
                cap_drop=["ALL"],
                detach=True,
            )
            
            container.start()
            
            try:
                wait_result = container.wait(timeout=self.config.timeout_sec)
                exit_code = wait_result.get("StatusCode", -1)
            except (Timeout,ConnectionError):
                timed_out = True
                exit_code = -1
                try:
                    container.kill()
                except (NotFound,APIError):
                    pass
                
            try:
                container.reload()
                container_state = container.attrs.get("State",{})
                oom_killed = container_state.get("OOMKilled", False)
                if oom_killed:
                    exit_code = 137
            except APIError:
                pass
            
            stdout_logs = container.logs(stdout=True, stderr=False).decode(errors="replace")
            stderr_logs = container.logs(stdout=False, stderr=True).decode(errors="replace")
            
            if timed_out:
                stderr_logs = (
                    f"Execution timed out after {self.config.timeout_sec}s.\n"
                    + stderr_logs
                )
            return {
                "exit_code": exit_code,
                "passed": exit_code == 0,
                "stdout": stdout_logs,
                "stderr": stderr_logs,
                "timed_out": timed_out,
                "oom_killed": oom_killed
            }
                
        except ImageNotFound:
            return{
                "exit_code": -1,
                "passed": False,
                "stdout": "",
                "stderr": f"Docker sandbox image '{self.config.image}' not found locally. Build it before running.",
                "timed_out": False,
                "oom_killed": False,
            }
        except APIError as api_err:
            return{
                "exit_code": -1,
                "passed": False,
                "stdout": "",
                "stderr": f"Docker API operational failure: {api_err}",
                "timed_out": False,
                "oom_killed": False,
            }
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except APIError:
                    pass
                
    def close(self) -> None:
        try:
            self.client.close()
        except APIError:
            pass