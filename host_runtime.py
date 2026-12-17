#!/usr/bin/env python3
"""Link and run the existing engine's Linux guest fixture; never build PS5."""
import ctypes
import hashlib
import json
import os
import pty
import re
import runpy
import shlex
import socket
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

from bench import provenance
from report_markdown import bounded_capture, scan_runtime_streams, archive_runtime_streams
from frame_evidence import qualifies_frame

BUILD_ID = "host-runtime-link"
FIXTURE_ID = "host-runtime-ipc-fixture"
EXEFS_ID = "host-runtime-ns2-exefs"
FRAME_ID = "host-runtime-vulkan-frame"

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def snapshot_original_timeout(pgid, work):
    """Bounded /proc observation of the ORIGINAL timed-out Vulkan game.

    The debug replay starts a different process and can crash Lavapipe, so
    replay stacks cannot establish why the original guest stopped. Inspect
    only tasks in the exact process group we launched; never resolve a name
    to a PID or signal another process. This observation is NOT a frame PASS.
    """
    if os.name != "posix" or not isinstance(pgid, int) or pgid <= 0:
        return
    records = []
    try:
        pids = sorted((p for p in Path("/proc").iterdir() if p.name.isdecimal()),
                      key=lambda p: int(p.name))
        for proc_dir in pids:
            try:
                pid = int(proc_dir.name)
                if os.getpgid(pid) != pgid:
                    continue
                tasks = sorted((proc_dir / "task").iterdir(),
                               key=lambda t: int(t.name))
                for task in tasks:
                    if len(records) >= 192:
                        break
                    try:
                        name = (task / "comm").read_text().strip()[:24]
                        wchan = (task / "wchan").read_text().strip()[:96]
                        status = (task / "status").read_text()
                        state = next((line[6:].strip() for line in status.splitlines()
                                      if line.startswith("State:")), "unknown")
                        records.append(f"pid={pid} tid={task.name} comm={name} "
                                       f"state={state} wchan={wchan}")
                    except (OSError, UnicodeError, ValueError):
                        continue
            except (OSError, ValueError):
                continue
            if len(records) >= 192:
                break
        if records:
            destination = Path(work) / "original-timeout-threads.txt"
            destination.write_text(
                "scope=original-execution-only evidence=procfs-wchan "
                "not_user_backtrace not_gpu_scanout\n" +
                "\n".join(records) + "\n")
    except (OSError, ValueError):
        # A denied procfs lookup must never mask the original game timeout.
        return


def snapshot_shutdown_backtrace(pgid, work, binary):
    """One bounded stack sample of our own still-live, exact executable."""
    output = Path(work) / "original-timeout-backtrace.txt"
    try:
        # Only investigate the exit boundary that two runs have reproduced.
        if "game_capture_shutdown\tPASS" not in (Path(work) / "result.tsv").read_text():
            return
        candidates = []
        expected = Path(binary).resolve(strict=True)
        for proc in Path("/proc").iterdir():
            if not proc.name.isdecimal():
                continue
            try:
                pid = int(proc.name)
                if (os.getpgid(pid) == pgid and proc.stat().st_uid == os.getuid()
                        and (proc / "exe").resolve(strict=True) == expected):
                    candidates.append(pid)
            except (OSError, ValueError):
                continue
        if len(candidates) != 1:
            raise ValueError("No unique original runtime in the owned process group")
        pid = candidates[0]
        fd = os.pidfd_open(pid)
        try:
            signal.pidfd_send_signal(fd, 0)
            if (os.getpgid(pid) != pgid or
                    (Path("/proc") / str(pid) / "exe").resolve(strict=True) != expected):
                raise ValueError("Original runtime identity changed")
            with output.open("wb") as stream:
                stream.write(b"scope=original-execution-only evidence=bounded-gdb-shutdown-stack\n")
                stream.flush()
                result = subprocess.run(
                    ["gdb", "-nx", "-nh", "-batch", "-iex", "set auto-load off",
                     "-iex", "set debuginfod enabled off", "-ex", "set pagination off",
                     "-ex", f"attach {pid}", "-ex", "thread apply all bt 24",
                     "-ex", "detach"],
                    stdout=stream, stderr=subprocess.STDOUT, timeout=15, check=False)
                stream.write(f"\nGDB_SHUTDOWN_STACK_EXIT {result.returncode}\n".encode())
        finally:
            os.close(fd)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        with output.open("ab") as stream:
            stream.write(("Original shutdown stack unavailable: " + str(error)[:500] + "\n").encode())


def run_logged(args, cwd, out, err, timeout, *, shutdown_debug_binary=None):
    with out.open("ab") as stdout, err.open("ab") as stderr:
        proc = subprocess.Popen(args, cwd=cwd, stdout=stdout, stderr=stderr,
                                start_new_session=True,
                                env={**os.environ, "PROSPEROEDEN_DEPS_OFFLINE":"1",
                                     "PYTHONDONTWRITEBYTECODE":"1"})
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # One passive snapshot, before termination, of this process
            # group's REAL guest threads. No ptrace and no replayed executable.
            if args and args[0] == "xvfb-run" and "encore-frame" in args:
                snapshot_original_timeout(proc.pid, cwd)
                if shutdown_debug_binary is not None:
                    snapshot_shutdown_backtrace(proc.pid, cwd, shutdown_debug_binary)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise
        if rc:
            raise subprocess.CalledProcessError(rc, args)


def replay_timeout_backtrace(args, work, log, timeout):
    """Launch only this test's ELF under GDB; never attach to another process."""
    command = ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24",
               "gdb", "-nx", "-nh", "-iex", "set auto-load off",
               "--interpreter=mi2", "--args", *args]
    # Keep guest output out of the MI protocol. In particular a guest cannot
    # fabricate a thread-group-started record or hide a real stop notification.
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    try:
        _replay_timeout_mi(command, work, log, timeout, master, os.ttyname(slave))
    finally:
        os.close(slave)
        os.close(master)


def _replay_timeout_mi(command, work, log, timeout, master, tty):
    # This one bounded GDB replay is diagnostic, never a graphical PASS.
    # Unlike the ordinary Vulkan qualification, enable the installed Khronos
    # validation layer to distinguish VUID-reported invalid image views from
    # a driver fault. Do not alter shader caches, SPIR-V or driver debug flags.
    with log.open("wb") as dst, log.open("rb") as src, (work/"inferior.log").open("wb") as guest:
        proc = subprocess.Popen(command, cwd=work, stdin=subprocess.PIPE,
                                stdout=dst, stderr=subprocess.STDOUT,
                                start_new_session=True,
                                env={**os.environ, "PROSPEROEDEN_DEPS_OFFLINE":"1",
                                     "PYTHONDONTWRITEBYTECODE":"1",
                                     "VK_INSTANCE_LAYERS":"VK_LAYER_KHRONOS_validation"})
        pending = b""
        inferior_fd = None
        inferior_pid = None
        deferred_stops = []
        def send(command):
            proc.stdin.write((command + "\n").encode())
            proc.stdin.flush()
        def drain_guest():
            # A bounded nonblocking drain keeps the inferior's PTY writable
            # while the debugger and the original timeout retain their bounds.
            for _ in range(32):
                try:
                    chunk = os.read(master, 16384)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                guest.write(chunk)
            guest.flush()
        def wait_for(prefixes, seconds):
            nonlocal pending, inferior_fd, inferior_pid
            if b"*stopped," in prefixes and deferred_stops:
                return deferred_stops.pop(0)
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                drain_guest()
                pending += src.read(65536)
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    # Hold a Linux pidfd for the inferior launched by THIS
                    # debugger, never resolve a process name or reuse a PID.
                    started = re.fullmatch(rb'=thread-group-started,id="i1",pid="([1-9][0-9]*)"', line)
                    if started and inferior_fd is None:
                        try:
                            inferior_pid = int(started[1])
                            inferior_fd = os.pidfd_open(inferior_pid)
                        except OSError:
                            pass  # The ordinary MI interrupt remains available.
                    if line.startswith(prefixes):
                        return line
                    if line.startswith(b"*stopped,"):
                        # A non-stop signal can arrive during an unrelated MI
                        # command. Do not lose the event before its stack query.
                        deferred_stops.append(line)
                if len(pending) > 65536:
                    pending = b""  # An unbounded inferior output line is not MI evidence.
                if proc.poll() is not None:
                    return b""
                time.sleep(0.05)
            return b""
        try:
            for setting in ("mi-async on", "non-stop on", "confirm off", "pagination off",
                            "debuginfod enabled off", "disable-randomization off",
                            "print frame-arguments none"):
                send("1-gdb-set " + setting)
                if not wait_for((b"1^done", b"1^error"), 5).startswith(b"1^done"):
                    raise ValueError("GDB MI setup failed: " + setting)
            # Stop BEFORE delivering a potentially fatal signal. The previous
            # runs showed group exit plus a thread in anon_pipe_write, consistent
            # with (but not proof of) a core dump. A legitimate JIT fault can
            # still be handled: capture the first-chance stack and pass it on.
            for sig in ("SIGSEGV", "SIGBUS", "SIGILL", "SIGABRT", "SIGFPE", "SIGSYS"):
                send(f'2-interpreter-exec console "handle {sig} stop print pass"')
                if not wait_for((b"2^done", b"2^error"), 5).startswith(b"2^done"):
                    raise ValueError("GDB signal configuration failed: " + sig)
            send('2-interpreter-exec console "handle SIGSTOP stop print nopass"')
            if not wait_for((b"2^done", b"2^error"), 5).startswith(b"2^done"):
                raise ValueError("GDB SIGSTOP configuration failed")
            send("2-inferior-tty-set " + tty)
            if not wait_for((b"2^done", b"2^error"), 5).startswith(b"2^done"):
                raise ValueError("GDB could not isolate inferior output")
            # Preserve the exact NRO path and --game/--vulkan from --args.
            # A CLI run containing redirections replaces the inferior arguments.
            send("3-exec-run")
            if not wait_for((b"3^running", b"3^done", b"3^error"), 5).startswith((b"3^running", b"3^done")):
                raise ValueError("GDB could not launch the test ELF")
            deadline = time.monotonic() + timeout
            faults = 0
            while time.monotonic() < deadline:
                stopped = wait_for((b"*stopped,", b"=thread-group-exited,"),
                                   max(0, deadline - time.monotonic()))
                if not stopped:
                    break
                if b'reason="exited' in stopped or stopped.startswith(b"=thread-group-exited,"):
                    raise ValueError("GDB replay exited; first-chance signal records retained")
                if b'reason="signal-received"' not in stopped:
                    break
                thread = re.search(rb'(?:^|,)thread-id="([1-9][0-9]*)"', stopped)
                if not thread:
                    raise ValueError("GDB signal stop lacks an exact thread id")
                tid = thread[1].decode("ascii")
                faults += 1
                dst.write(b"ENCORE_GDB_FIRST_CHANCE " + stopped + b"\n")
                dst.flush()
                send(f"8-stack-list-frames --thread {tid} 0 23")
                stack = wait_for((b"8^done", b"8^error"), 2)
                # A driver SIGSEGV is a first-chance stop, not proof of a
                # fatal crash: the guest may have registered a signal handler.
                # Preserve the frame and owners once, then deliver the signal.
                if (b'signal-name="SIGSEGV"' in stopped and
                    re.search(rb'from="[^"]*/libvulkan_lvp\.so"', stopped) and
                    stack.startswith(b"8^done")):
                    # The driver is already stopped at first-chance SIGSEGV.
                    # Capture the other threads once, before releasing the
                    # inferior: the rendering owner's stack can name the
                    # Vulkan resource call responsible for this crash.
                    # This is bounded and best-effort; unavailable stacks
                    # must never turn a failed guest frame into PASS.
                    send("10-exec-interrupt --all")
                    wait_for((b"10^done", b"10^error"), 2)
                    send("11-thread-info")
                    inventory = wait_for((b"11^done", b"11^error"), 2)
                    if inventory.startswith(b"11^done"):
                        dst.write(b"ENCORE_GDB_FIRST_CHANCE_THREADS " + inventory + b"\n")
                        dst.flush()
                        send('12-interpreter-exec console "thread apply all -s bt 12"')
                        stacks = wait_for((b"12^done", b"12^error"), 3)
                        if stacks.startswith(b"12^done"):
                            dst.write(b"ENCORE_GDB_FIRST_CHANCE_OWNER_STACKS_CAPTURED\n")
                            dst.flush()
                    dst.write(b"ENCORE_GDB_DRIVER_FIRST_CHANCE_STACKS_CAPTURED\n")
                    dst.flush()
                    # Other owners were stopped to unwind their frames. Resume
                    # ALL of them, including the thread with the pending
                    # SIGSEGV. GDB is configured with "handle ... pass".
                    send("13-exec-continue --all")
                    resumed = wait_for((b"13^running", b"13^error"), 3)
                    if not resumed.startswith(b"13^running"):
                        dst.write(b"ENCORE_GDB_DRIVER_SIGNAL_RESUME_UNCONFIRMED\n")
                        dst.flush()
                        return
                    dst.write(b"ENCORE_GDB_DRIVER_SIGNAL_DELIVERED\n")
                    dst.flush()
                    # A core dump may take time. Observe a bounded post-signal
                    # window, but never classify a mere GDB stop as a crash.
                    # -exec-interrupt --all produces synthetic first-chance
                    # signal-name="0" notifications for every interrupted owner.
                    # They are not new faults and must not hide a fatal exit.
                    post_deadline = min(deadline, time.monotonic() + 5)
                    observation = b""
                    while time.monotonic() < post_deadline:
                        event = wait_for((b"*stopped,", b"=thread-group-exited,"),
                                         max(0, post_deadline - time.monotonic()))
                        if not event:
                            break
                        if b'signal-name="0"' in event:
                            continue
                        observation = event
                        break
                    if b'reason="exited-signalled"' in observation:
                        dst.write(b"ENCORE_GDB_DRIVER_FATAL_SIGNAL " + observation + b"\n")
                    elif observation.startswith(b"=thread-group-exited,"):
                        dst.write(b"ENCORE_GDB_DRIVER_GROUP_EXIT " + observation + b"\n")
                    elif b'reason="signal-received"' in observation:
                        dst.write(b"ENCORE_GDB_DRIVER_SUBSEQUENT_SIGNAL " + observation + b"\n")
                    else:
                        dst.write(b"ENCORE_GDB_DRIVER_POST_SIGNAL_UNCONFIRMED\n")
                    dst.flush()
                    return
                if faults >= 64:
                    raise ValueError("GDB first-chance limit reached; no fatal attribution inferred")
                # Continue only the reported stopped thread. The configured
                # pass policy preserves the inferior's real signal handling.
                send(f"9-exec-continue --thread {tid}")
                if not wait_for((b"9^running", b"9^error"), 2).startswith(b"9^running"):
                    raise ValueError("GDB could not continue the first-chance thread")
            if proc.poll() is not None:
                raise ValueError("GDB replay exited before collecting live threads")
            # Sample only the debugger-created inferior before interruption.
            # Kernel wait channels are useful even when GDB cannot unwind
            # one of the threads. No extra runtime replay or guest logging.
            if inferior_fd is not None:
                try:
                    signal.pidfd_send_signal(inferior_fd, 0)
                    tasks = Path(f"/proc/{inferior_pid}/task")
                    with (work/"thread-waits.txt").open("w") as waits:
                        status = tasks.parent/"status"
                        for line in status.read_text().splitlines():
                            if line.startswith(("State:", "CoreDumping:", "Threads:",
                                                "SigPnd:", "ShdPnd:", "SigBlk:", "SigCgt:")):
                                print(line, file=waits)
                        for task in sorted(tasks.iterdir(), key=lambda p: int(p.name))[:256]:
                            try:
                                comm = (task/"comm").read_text().strip()
                                wchan = (task/"wchan").read_text().strip()
                                stat = (task/"stat").read_text().rsplit(")",1)[1].split()
                                print(task.name, comm, stat[0], stat[11], stat[12],
                                      wchan, sep="\t", file=waits)
                            except (OSError, ValueError, IndexError):
                                continue
                except OSError:
                    pass
            # All-stop mode repeatedly acknowledged the interrupt without
            # reporting any stopped inferior. Non-stop mode can expose stacks
            # for individual threads even if another cannot be interrupted.
            send("4-exec-interrupt --all")
            wait_for((b"4^done", b"4^error"), 3)
            wait_for((b"*stopped,",), 3)
            send("5-thread-info")
            info = wait_for((b"5^done", b"5^error"), 3)
            if not info.startswith(b"5^done"):
                raise ValueError("GDB thread inventory unavailable")
            # GDB's -s flag skips running/unavailable threads. Keep partial
            # stacks; do not require a global stop or report a false PASS.
            send('7-interpreter-exec console "thread apply all -s bt 16"')
            if not wait_for((b"7^done", b"7^error"), 3).startswith(b"7^done"):
                raise ValueError("GDB partial backtrace unavailable")
            send("6-gdb-exit")
            proc.wait(timeout=3)
        finally:
            if inferior_fd is not None:
                try:
                    # An inferior with its own PTY may have a different
                    # process group. Reap only our pinned replay process.
                    signal.pidfd_send_signal(inferior_fd, signal.SIGKILL)
                except OSError:
                    pass
                finally:
                    os.close(inferior_fd)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            proc.stdin.close()
            drain_guest()


# Exact shared vertex module observed in the public NS2 homebrew captures.
# This is a fixed diagnostic input identity, not a title/runtime workaround.
VERTEX_PROBE_SHA256 = "58647c499e3a08e3d9c4afe52bd229a647cd777cee9cb6550b87b04a5e4a171c"
_vertex_probe_result = None
# Exact NCES fragment module, separately qualified from the vertex control.
FRAGMENT_PROBE_SHA256 = "b608f2fd954e2d4c8782990ddc4832024aaaadf489b50ff7a2db32bf9648ff00"

def probe_captured_vertex(module, work):
    global _vertex_probe_result
    if _vertex_probe_result is not None:
        return "VERTEX_PROBE_REUSED identical_sha256\n" + _vertex_probe_result
    source = Path(__file__).resolve().with_name("vertex_probe.cpp")
    executable = work / "vertex-probe"
    result = ""
    try:
        # Validate the precise module with the feature the witness enables.
        validated = subprocess.run(
            ["spirv-val", "--target-env", "vulkan1.3", "--uniform-buffer-standard-layout", str(module)],
            capture_output=True, text=True, errors="replace", timeout=2)
        if validated.returncode != 0:
            return ("VERTEX_PROBE_UNAVAILABLE validation_failed target=vulkan1.3\n"
                    + (validated.stderr + validated.stdout)[:3000])
        build = subprocess.run(["c++", "-std=c++20", "-O2", str(source),
                                "-lvulkan", "-o", str(executable)],
                               capture_output=True, text=True, errors="replace", timeout=12)
        if build.returncode != 0:
            return "VERTEX_PROBE_UNAVAILABLE compile_failed\n" + build.stderr[:3000]
        run = subprocess.run([str(executable), str(module)], cwd=work,
                             capture_output=True, text=True, errors="replace", timeout=12)
        result = f"VERTEX_PROBE_EXIT {run.returncode}\n" + (run.stdout + run.stderr)[:6000]
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        result = "VERTEX_PROBE_TIMEOUT\n" + output[:6000]
    except OSError as error:
        result = "VERTEX_PROBE_UNAVAILABLE " + str(error)[:300]
    _vertex_probe_result = result
    return result

def probe_captured_fragment(module, work):
    source = Path(__file__).resolve().with_name("vertex_probe.cpp")
    assembly = source.with_name("fragment_probe_vertex.spvasm")
    executable = work / "vertex-probe"
    vertex = work / "fragment-probe-vertex.spv"
    try:
        # Keep the original module unchanged. The synthetic vertex input has
        # only the position and two varyings required by this fragment module.
        commands = [
            ("assemble", ["spirv-as", "--target-env", "vulkan1.3", str(assembly), "-o", str(vertex)]),
            ("validate-control", ["spirv-val", "--target-env", "vulkan1.3", str(vertex)]),
            ("validate-capture", ["spirv-val", "--target-env", "vulkan1.3", str(module)]),
        ]
        if not executable.is_file():
            commands.append(("compile", ["c++", "-std=c++20", "-O2", str(source),
                                         "-lvulkan", "-o", str(executable)]))
        for phase, command in commands:
            checked = subprocess.run(command, capture_output=True, text=True,
                                     errors="replace", timeout=12 if phase == "compile" else 2)
            if checked.returncode != 0:
                return (f"FRAGMENT_PROBE_UNAVAILABLE {phase} exit={checked.returncode}\n"
                        + (checked.stdout + checked.stderr)[:3000])
        run = subprocess.run([str(executable), str(vertex), str(module)], cwd=work,
                             capture_output=True, text=True, errors="replace", timeout=12)
        return f"FRAGMENT_PROBE_EXIT {run.returncode}\n" + (run.stdout + run.stderr)[:6000]
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        return "FRAGMENT_PROBE_TIMEOUT\n" + output[:6000]
    except OSError as error:
        return "FRAGMENT_PROBE_UNAVAILABLE " + str(error)[:300]


def probe_captured_pair(vertex, fragment, work, push=False):
    """Run both exact captured modules in the already built witness.

    Synthetic buffers, texture and static pipeline state are unchanged.
    Zero fragment invocations after a completed fence are inconclusive:
    the synthetic uniforms/vertices need not produce visible geometry.
    """
    prefix = "PUSH_PAIR_PROBE" if push else "PAIRED_PROBE"
    executable = work / "vertex-probe"
    if not executable.is_file():
        return f"{prefix}_UNAVAILABLE executable_missing"
    try:
        command = [str(executable), str(vertex), str(fragment)]
        if push:
            command.append("push")
        run = subprocess.run(command, cwd=work,
                             capture_output=True, text=True, errors="replace", timeout=12)
        output = (run.stdout + run.stderr)[:6000]
        if (run.returncode == 0 and
                "VERTEX_PROBE_PHASE fence-complete" in output and
                "FRAGMENT_PROBE_PASS" in output and
                (not push or "VERTEX_PROBE_PHASE push-descriptor-template" in output)):
            status = "PASS"
        elif run.returncode == 77:
            status = "UNAVAILABLE"
        elif ("VERTEX_PROBE_PHASE fence-complete" in output and
              re.search(r"^FRAGMENT_PROBE_INVOCATIONS 0$", output, re.MULTILINE)):
            status = "INCONCLUSIVE no_fragment_coverage"
        else:
            status = "FAIL"
        output = output.replace("FRAGMENT_PROBE_INVOCATIONS", f"{prefix}_FRAGMENT_INVOCATIONS")
        output = output.replace("FRAGMENT_PROBE_PASS synthetic_vertex_texture static_state",
                                f"{prefix}_EXECUTION captured_modules synthetic_resources static_state")
        return f"{prefix}_{status} exit={run.returncode}\n" + output
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        return f"{prefix}_TIMEOUT\n" + output[:6000]
    except OSError as error:
        return f"{prefix}_UNAVAILABLE " + str(error)[:300]


def summarize_replay_spirv(work):
    """Validate actual driver-received modules; publish metadata, not binaries."""
    receipt = work / "spirv-validation.txt"
    deadline = time.monotonic() + 12
    vertex_candidate = None
    fragment_candidate = None
    with receipt.open("w") as out:
        modules = []
        for source, directory, pattern in (
            ("Encore", work / "user" / "dump", r"[0-9a-fA-F]{16}_[0-9a-fA-F]{16}\.spv"),
            ("Mesa", work / "spirv", r"(?:0x)?[0-9a-fA-F]{8,128}\.(?:vert|frag|geom|tesc|tese|comp|mesh|task|spv)"),
        ):
            found = []
            if directory.is_dir() and not directory.is_symlink() and not directory.parent.is_symlink():
                for p in directory.iterdir():
                    if (p.is_file() and not p.is_symlink()
                        and re.fullmatch(pattern, p.name)
                        and 20 <= p.stat().st_size <= 1024*1024):
                        found.append(p)
                found.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
            print(f"SPIRV_CAPTURE_SOURCE {source} count={len(found)}", file=out)
            # Prefer real Encore shader modules if Mesa produced many
            # internal modules. The budget remains bounded across both.
            modules.extend((source, p) for p in found[-32:])
        print(f"SPIRV_CAPTURE_COUNT {len(modules)} (includes driver/internal shaders)", file=out)
        if not modules:
            print("SPIRV_CAPTURE_UNAVAILABLE", file=out)
        for source, module in modules[:32]:
            if time.monotonic() >= deadline:
                print("SPIRV_VALIDATION_BUDGET_EXHAUSTED", file=out)
                break
            with module.open("rb") as stream:
                if stream.read(4) != bytes.fromhex("03022307"):
                    print(f"SPIRV_CAPTURE_INVALID_MAGIC {module.name}", file=out)
                    continue
            module_digest = digest(module)
            print(f"MODULE {source} {module.name} bytes={module.stat().st_size} sha256={module_digest}", file=out)
            if source == "Encore" and module_digest == VERTEX_PROBE_SHA256:
                vertex_candidate = module
            if source == "Encore" and module_digest == FRAGMENT_PROBE_SHA256:
                fragment_candidate = module
            for tool in (("spirv-val", "--target-env", "vulkan1.3"),
                         ("spirv-dis", "--no-color")):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    print("SPIRV_VALIDATION_BUDGET_EXHAUSTED", file=out)
                    break
                try:
                    result = subprocess.run([*tool, str(module)], capture_output=True,
                                            text=True, errors="replace", timeout=min(2, remaining))
                except (OSError, subprocess.SubprocessError) as error:
                    print(f"{tool[0]} unavailable: {str(error)[:300]}", file=out)
                    continue
                print(f"{tool[0]} exit={result.returncode}", file=out)
                if tool[0] == "spirv-val":
                    diagnostic = result.stderr + result.stdout
                    print(diagnostic[:2000], file=out)
                    # Preserve the baseline result. A second validation can
                    # distinguish a feature-dependent layout from other errors;
                    # it does not establish that the device enabled the feature.
                    if (result.returncode != 0 and
                        "uniform buffer" in diagnostic.lower() and
                        ("stride" in diagnostic.lower() or "layout" in diagnostic.lower())):
                        remaining = deadline - time.monotonic()
                        if remaining > 0:
                            try:
                                alternate = subprocess.run(
                                    [*tool, "--uniform-buffer-standard-layout", str(module)],
                                    capture_output=True, text=True, errors="replace",
                                    timeout=min(2, remaining))
                                print("spirv-val uniform-buffer-standard-layout "
                                      f"exit={alternate.returncode} (conditional feature check)",
                                      file=out)
                                print((alternate.stderr + alternate.stdout)[:2000], file=out)
                            except (OSError, subprocess.SubprocessError) as error:
                                print("spirv-val conditional check unavailable: "
                                      + str(error)[:300], file=out)
                elif result.returncode == 0:
                    # Only interface/descriptor/type metadata, not shader bodies.
                    metadata = [line.strip() for line in result.stdout.splitlines()
                                if re.search(r"\bOp(?:EntryPoint|ExecutionMode|Capability|Extension|Decorate|MemberDecorate|TypePointer|TypeArray|TypeRuntimeArray|TypeStruct|TypeImage|TypeSampledImage|Variable)\b", line)]
                    print("\n".join(metadata[:256])[:20000], file=out)
                else:
                    print(result.stderr[:1000], file=out)

        vertex_result = ""
        fragment_result = ""
        if vertex_candidate is None:
            print("VERTEX_PROBE_NOT_TESTED exact observed module absent", file=out)
        else:
            vertex_result = probe_captured_vertex(vertex_candidate, work)
            print(vertex_result, file=out)
        if fragment_candidate is None:
            print("FRAGMENT_PROBE_NOT_TESTED exact observed NCES module absent", file=out)
        else:
            fragment_result = probe_captured_fragment(fragment_candidate, work)
            print(fragment_result, file=out)
        if (vertex_candidate is not None and fragment_candidate is not None and
                "VERTEX_PROBE_EXIT 0\n" in vertex_result and
                "VERTEX_PROBE_PASS" in vertex_result and
                "FRAGMENT_PROBE_EXIT 0\n" in fragment_result and
                "FRAGMENT_PROBE_PASS" in fragment_result):
            pair_result = probe_captured_pair(vertex_candidate, fragment_candidate, work)
            print(pair_result, file=out)
            if "PAIRED_PROBE_PASS exit=0\n" in pair_result:
                print(probe_captured_pair(vertex_candidate, fragment_candidate, work, push=True), file=out)
            else:
                print("PUSH_PAIR_PROBE_NOT_TESTED classic pair PASS missing", file=out)
        else:
            print("PAIRED_PROBE_NOT_TESTED exact pair or independent PASS missing", file=out)
            print("PUSH_PAIR_PROBE_NOT_TESTED exact pair or independent PASS missing", file=out)


def diagnose_timeout(args, log, timeout, setup=None, trace_dir=None):
    """Replay only after the normal NS2 Vulkan observation timed out."""
    try:
        with tempfile.TemporaryDirectory(prefix="encore-gdb-timeout-") as tmp:
            work = Path(tmp)
            (work / "user").mkdir()
            try:
                if setup is not None:
                    staged = setup(work)
                    if staged is not None:
                        if digest(staged) != digest(Path(args[1])):
                            raise ValueError("GDB replay staged executable differs")
                        args = [args[0], str(staged), *args[2:]]
                replay_timeout_backtrace(args, work, log, timeout)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                with log.open("ab") as dst:
                    dst.write(("GDB timeout replay unavailable: " + str(error)[:500] + "\n").encode())
            finally:
                if trace_dir is not None:
                    summarize_replay_spirv(work)
                    return archive_runtime_streams(trace_dir, {
                        "debugger.log": log,
                        "inferior.log": work/"inferior.log",
                        "thread-waits.txt": work/"thread-waits.txt",
                        "spirv-validation.txt": work/"spirv-validation.txt",
                        "eden_log.txt": work/"user/log/eden_log.txt",
                        "eden_log.txt.old": work/"user/log/eden_log.txt.old",
                    }, phase="separate-timeout-replay")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        with log.open("ab") as dst:
            dst.write(("GDB timeout replay unavailable: " + str(error)[:500] + "\n").encode())
        return {"phase": "separate-timeout-replay", "error": str(error)[:500]}


# Only two exact, observed stdout receipts are non-lifecycle telemetry.
# Preserve unknown lines and FAIL receipts so validators remain fail-closed.
HOST_STDOUT_TELEMETRY = {
    "EDEN_SOCKET_PRIME write=1 write_errno=0 read=1 read_errno=0 value=90",
    "EDEN_GPU_WORKER_STACK bytes=1048576",
}

def lifecycle_receipt(text):
    return "\n".join(line for line in text.splitlines()
                     if line not in HOST_STDOUT_TELEMETRY)

def diagnose_sigsegv(args, log, exc, *, xvfb=False, setup=None):
    """Replay only a crashing fixture, using the same linked ELF, in fresh storage."""
    expected = (-signal.SIGSEGV, 128 + signal.SIGSEGV) if xvfb else (-signal.SIGSEGV,)
    if exc.returncode not in expected:
        return
    with log.open("ab") as dst:
        dst.write(b"\n--- GDB replay of original SIGSEGV (diagnostic only) ---\n")
    # A JIT/fastmem handler can legitimately consume SIGSEGV. Pass signals
    # to the inferior and record a bounded sequence rather than assume the
    # first stop is the fatal one. Never change the original test outcome.
    try:
        with tempfile.TemporaryDirectory(prefix="encore-gdb-replay-") as tmp:
            work = Path(tmp)
            (work / "user").mkdir()
            if setup is not None:
                staged = setup(work)
                if staged is not None:
                    if digest(staged) != digest(Path(args[1])):
                        raise ValueError("GDB replay staged executable differs")
                    args = [args[0], str(staged), *args[2:]]
            script = work / "capture.gdb"
            # A/B: retain the ordinary multi-worker guest execution, but make
            # NCES's bounded diagnostic replay use one Lavapipe rendering worker.
            # This distinguishes a driver worker race from a data/command fault
            # without changing production, shaders, game settings or PASS rules.
            single_worker = log.name.startswith("ns2-nces")
            if single_worker:
                with log.open("ab") as dst:
                    dst.write(b"ENCORE_LVP_AB_REPLAY LP_NUM_THREADS=1 (diagnostic only)\n")
            script.write_text("""set pagination off
set confirm off
set debuginfod enabled off
set disable-randomization off
set print thread-events off
set print frame-arguments none
set environment VK_INSTANCE_LAYERS VK_LAYER_KHRONOS_validation
""" + ("set environment LP_NUM_THREADS 1\n" if single_worker else "") + """set $encore_faults = 0
handle SIGSEGV stop print pass
catch signal SIGSEGV
commands
  silent
  set $encore_faults = $encore_faults + 1
  printf "ENCORE_GDB_SIGSEGV stop=%d pc=%p\\n", $encore_faults, $pc
  bt 24
  if $encore_faults == 1
    info registers rip rax rbx rcx rdx rsi rdi rbp rsp r8 r9 r10 r11 r12 r13 r14 r15
    x/i $pc
    thread apply all bt 8
  end
  if $encore_faults >= 8
    printf "ENCORE_GDB_SIGSEGV capture limit reached\\n"
    quit
  end
  continue
end
run
""")
            command = ["gdb", "-nx", "-nh", "-batch", "-iex", "set auto-load off",
                       "-x", str(script), "--args", *args]
            if xvfb:
                command = ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24", *command]
            run_logged(command, work, log, log, 90)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        with log.open("ab") as dst:
            dst.write(("GDB replay ended: " + str(error)[:500] + "\n").encode())

def qualified_configure(report_path, pair):
    if not report_path or not report_path.is_file():
        return False
    data = json.loads(report_path.read_text())
    matches = [c for c in data.get("cases", [])
               if c.get("id") == "boot-canonical-host-configure"]
    return (data.get("source_pair") == pair and len(matches) == 1
            and matches[0].get("status") == "PASS" and not data.get("errors"))

def build_receipt(engine, pair):
    folder = engine / "build/headless-host"
    binary = folder / "eden-headless"
    graph = folder / "compile_commands.json"
    lines = (folder / "source-pair.txt").read_text().splitlines()
    expected = ["engine=" + pair["engine"], "vendor=" + pair["vendor"],
                "profile=host-not-ps5"]
    if len(lines) != 4 or lines[:3] != expected:
        raise ValueError("linked binary source receipt does not match audited pair")
    sha = digest(binary)
    if lines[3] != sha + "  build/headless-host/eden-headless":
        raise ValueError("linked binary SHA-256 receipt mismatch")
    with binary.open("rb") as stream:
        elf = stream.read(20)
    if (len(elf) != 20 or elf[:6] != b"\x7fELF\x02\x01"
            or elf[18:20] != b"\x3e\x00"):
        raise ValueError("expected Linux x86-64 ELF")
    rows = json.loads(graph.read_text())
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty canonical compile graph")
    return binary, {"binary_sha256":sha, "compile_commands_sha256":digest(graph),
                    "compile_units":len(rows)}

def qualify(engine, out, host_report, data, *, include_exefs=True):
    pair = data["source_pair"]
    build = {"id":BUILD_ID, "status":"BLOCKED", "reason":"Canonical configuration not qualified"}
    fixture = {"id":FIXTURE_ID, "status":"BLOCKED", "reason":"No verified linked Linux runtime"}
    exefs = {"id":EXEFS_ID, "status":"BLOCKED", "reason":"No verified linked Linux runtime"}
    data["cases"].extend((build, fixture))
    if include_exefs:
        data["cases"].append(exefs)
    data["build"] = "BLOCKED"
    try:
        if not qualified_configure(host_report, pair):
            return
        started = time.monotonic()
        build_log = out / (BUILD_ID + ".log")
        print("Linking exact engine/vendor Linux runtime:", pair["engine"], pair["vendor"], flush=True)
        run_logged(["bash", "tools/build-headless-host.sh", "--runtime-only"],
                   engine, build_log, build_log, 7200)
        if provenance(engine) != pair:
            raise ValueError("source pair changed during linking")
        binary, receipt = build_receipt(engine, pair)
        data.update(receipt)
        build.update(status="PASS", reason="Exact engine/vendor Linux ELF linked; SHA-256 verified",
                     seconds=round(time.monotonic()-started, 2))
        data["build"] = "PASS"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        status = "TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "FAIL"
        build.update(status=status, reason=str(exc)[:500])
        data["build"] = status
        print("Linux link:", status, build["reason"], flush=True)
        return
    started = time.monotonic()
    log = out / (FIXTURE_ID + ".log")
    try:
        run_logged(["bash", "tools/build-core-fixture.sh"], engine, log, log, 180)
        nro = engine / "build/fixture/core-homebrew.nro"
        fixture["fixture_sha256"] = digest(nro)
        with tempfile.TemporaryDirectory(prefix="encore-runtime-fixture-") as tmp:
            work = Path(tmp)
            (work / "user").mkdir()
            try:
                args = [str(binary), str(nro)]
                try:
                    run_logged(args, work, work/"result.tsv", log, 90)
                except subprocess.CalledProcessError as exc:
                    diagnose_sigsegv(args, log, exc)
                    raise
                # The engine's existing validator expects only lifecycle TSV.
                # Preserve raw stdout before removing the two exact telemetry lines.
                result = work/"result.tsv"
                raw = result.read_text()
                (work/"result.raw.tsv").write_text(raw)
                result.write_text(lifecycle_receipt(raw) + "\n")
                run_logged([sys.executable, "-B", str(engine/"headless/check.py"),
                            str(work), "--services"], engine, log, log, 30)
            finally:
                # Preserve only test receipts and bounded diagnostic text.
                with log.open("ab") as dst:
                    for rel in ("result.raw.tsv", "result.tsv", "user/log/eden_log.txt"):
                        path = work / rel
                        if path.is_file():
                            dst.write(("\n--- " + rel + " ---\n").encode())
                            with path.open("rb") as src:
                                dst.write(src.read(2_000_000))
        if provenance(engine) != pair or digest(binary) != receipt["binary_sha256"]:
            raise ValueError("source pair or runtime changed during execution")
        fixture.update(status="PASS", reason="Existing validator certified guest timer, thread/event, SM/FS IPC, storage and clean exit",
                       seconds=round(time.monotonic()-started, 2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        fixture.update(status="TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "FAIL",
                       reason=str(exc)[:500], seconds=round(time.monotonic()-started, 2))
    if include_exefs:
        qualify_exefs(engine, out, data, binary, receipt, exefs)


def validate_exefs_receipt(result, stderr, guest_log, *, standalone=False, services=False):
    expected = ["session_start", "core_constructed", "core_initialized",
                "game_loaded", "cpu_manager_ready", "guest_exit_callback",
                "core_shutdown", "core_destroyed", "HEADLESS_COMPLETE"]
    if lifecycle_receipt(result).splitlines() != [stage + "\tPASS" for stage in expected]:
        raise ValueError("ExeFS lifecycle did not reach clean guest exit")
    generations = [line for line in stderr.splitlines()
                   if line.startswith("EDEN_HOST_PROCESS_GENERATION ")]
    expected_generation = 0 if standalone else 1
    if generations != [f"EDEN_HOST_PROCESS_GENERATION switch2={expected_generation}"]:
        raise ValueError("Real KProcess did not confirm expected generation")
    markers = ("EDEN_CORE_FIXTURE_PASS", "EDEN_GUEST_TIMER_PASS", "EDEN_GUEST_SYNC_PASS",
               "EDEN_GUEST_SERVICE_PASS", "EDEN_GUEST_STORAGE_PASS") if services else ("hello from HOS",)
    if any(guest_log.count(marker) != 1 for marker in markers) or "EDEN_CORE_FIXTURE_FAIL" in guest_log:
        raise ValueError("Missing or invalid guest service/debug receipts")
    if "<Critical>" in guest_log:
        raise ValueError("Guest debug receipt present, but critical runtime errors remain")
    if not standalone and not any("EDEN_EXEFS_GENERATION" in line and "switch2=1" in line
               and "extended_acid=1" in line for line in guest_log.splitlines()):
        raise ValueError("Effective ExeFS loader did not confirm extended NPDM")

def services_exefs(nro, npdm, *, integration=False):
    """Reuse Encore's own freestanding guest code; preserve its virtual layout."""
    if len(nro) < 0x80 or len(nro) > 5*4096 or nro[8:24] != b"HOMEBREWNRO0\0\0\0\0":
        raise ValueError("Expected the existing bounded core fixture NRO")
    if struct.unpack_from("<I", nro)[0] != 0x14000020 or struct.unpack_from("<I", nro, 24)[0] != len(nro):
        raise ValueError("Unexpected core fixture entry or image size")
    text, text_size, ro, ro_size, rw, rw_size, bss = struct.unpack_from("<7I", nro, 32)
    if (text != 0 or text_size != ro or ro+ro_size != rw or rw+rw_size != len(nro)
            or any(n <= 0 or n % 4096 for n in (text_size, ro_size, rw_size, bss))
            or bss > 65536 or any(nro[rw:])):
        raise ValueError("Unexpected core fixture segment geometry")
    image = bytearray(0x100)
    image[:4] = b"NSO0"
    for i, (offset, size) in enumerate(((text, text_size), (ro, ro_size), (rw, rw_size))):
        struct.pack_into("<IIII", image, 0x10+i*16, len(image), offset, size, bss if i == 2 else 0)
        struct.pack_into("<I", image, 0x60+i*4, size)
        image.extend(nro[offset:offset+size])
    # Extend ONLY the unsigned test NPDM's SVC allowlist to the calls made
    # by the existing timer/sync/SM/FS fixture. Keep core, title and FS policy.
    meta = bytearray(npdm)
    if len(meta) != 0x600 or meta[:4] != b"META" or meta[0x440:0x444] != b"ACID":
        raise ValueError("Unexpected synthetic NS2 metadata")
    svcs = (0x7, 0x8, 0x9, 0xa, 0xb, 0x11, 0x16, 0x17, 0x18,
            0x1e, 0x1f, 0x21, 0x26, 0x27, 0x45)
    if integration:
        svcs += (0x1, 0x4, 0x5, 0x6, 0x10, 0x29)
        # Existing integration guest pins four workers to cores 0..3.
        core_priority, = struct.unpack_from("<I", meta, 0x100)
        struct.pack_into("<I", meta, 0x100, (core_priority & 0x00ffffff) | (3 << 24))
    masks = [0xf | (group << 29) for group in range(3)]
    for svc in svcs:
        masks[svc//24] |= 1 << (5 + svc%24)
    struct.pack_into("<I", meta, 0xb4, 16)
    struct.pack_into("<III", meta, 0x104, *masks)
    return bytes(image), bytes(meta)


def compressed_nso(image, encode, flags):
    """Repackage the verified public NSO with the selected real compressor."""
    if len(image) < 0x100 or image[:4] != b"NSO0" or struct.unpack_from("<I", image, 0xC)[0]:
        raise ValueError("Expected the original uncompressed public NSO")
    packed = bytearray(image[:0x100])
    struct.pack_into("<I", packed, 0xC, flags)
    for i in range(3):
        slot = 0x10 + i * 0x10
        off, _, size = struct.unpack_from("<III", image, slot)
        stored, = struct.unpack_from("<I", image, 0x60 + 4*i)
        if not 0 < size <= 0x100000 or stored != size or off < 0x100 or off+size > len(image):
            raise ValueError("Unexpected public NSO segment layout")
        encoded = encode(image[off:off+size])
        if not encoded:
            raise ValueError("Empty compressed NSO segment")
        struct.pack_into("<I", packed, slot, len(packed))
        struct.pack_into("<I", packed, 0x60 + 4*i, len(encoded))
        packed.extend(encoded)
    return bytes(packed)


def lz4_nso(image):
    lib = ctypes.CDLL("liblz4.so.1")
    lib.LZ4_compressBound.argtypes = [ctypes.c_int]
    lib.LZ4_compressBound.restype = ctypes.c_int
    lib.LZ4_compress_default.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.LZ4_compress_default.restype = ctypes.c_int
    def encode(data):
        size = len(data)
        src = ctypes.create_string_buffer(data)
        bound = lib.LZ4_compressBound(size)
        dst = ctypes.create_string_buffer(bound)
        count = lib.LZ4_compress_default(src, dst, size, bound)
        if count <= 0:
            raise ValueError("Independent LZ4 encoding failed")
        return dst.raw[:count]
    return compressed_nso(image, encode, 7)


def zbic_nso(image, engine, work, log):
    # Reuse the already materialized, pinned upstream codec sources; compile
    # only the fixture encoder, not another runtime. Kinnay setup.py uses
    # the same ZSTD_ZBIC_SUPPORT macro and ZSTD_compress API.
    source = engine / "vendor/sources/zbic/src"
    for filename, expected in (
        ("zstd.c", "72ea32f002daaf267429604d9d2d137a93668666"),
        ("zstd.h", "75d55829e7adc0d8d38819fe6641cd8d87096cf2"),
        ("zstd_errors.h", "f29c87e14bd693bfd01fbf5a3eabf95042743735"),
    ):
        data = (source/filename).read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if blob != expected:
            raise ValueError("Pinned ZBIC encoder source mismatch: " + filename)
    shared = work / "fixture-zbic.so"
    run_logged(["cc", "-O1", "-fPIC", "-shared", "-DZSTD_ZBIC_SUPPORT=1",
                str(source/"zstd.c"), "-o", str(shared)], work, log, log, 120)
    lib = ctypes.CDLL(str(shared))
    lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
    lib.ZSTD_compressBound.restype = ctypes.c_size_t
    lib.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                 ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.ZSTD_compress.restype = ctypes.c_size_t
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    def encode(data):
        size = len(data)
        src = ctypes.create_string_buffer(data)
        bound = lib.ZSTD_compressBound(size)
        dst = ctypes.create_string_buffer(bound)
        count = lib.ZSTD_compress(dst, bound, src, size, 3)
        if lib.ZSTD_isError(count) or not 0 < count <= bound:
            raise ValueError("Pinned ZBIC encoding failed")
        frame = dst.raw[:count]
        if not frame.startswith(b"ZBIC"):
            raise ValueError("Encoder did not emit a ZBIC frame")
        return frame
    return compressed_nso(image, encode, 0x87)


def extracted_nsp(main, npdm):
    """PFS0 with exactly the two verified ExeFS members; no keys or title data."""
    names = b"main\0main.npdm\0"
    entries = (struct.pack("<QQII", 0, len(main), 0, 0) +
               struct.pack("<QQII", len(main), len(npdm), 5, 0))
    return struct.pack("<4sIII", b"PFS0", 2, len(names), 0) + entries + names + main + npdm


def nup_fixture(engine, main, npdm):
    """Use the engine-owned NUP builder with the already verified executable."""
    title, = struct.unpack_from("<Q", npdm, 0x90)
    builder = runpy.run_path(str(engine/"tools/nup-v1-content-fixture.py"))["build"]
    image = builder([{"title_id": title, "version": 1, "kind": 0,
                      "files": {"exefs/main": main, "exefs/main.npdm": npdm,
                                "romfs/fixture.txt": b"Encore public guest fixture"}}])
    if not image.startswith(b"NUP\x01"):
        raise ValueError("Expected engine-owned NUP v1 fixture")
    identity = (f"EDEN_NUP_CONTENT_ID npdm={title:016X} package={title:016X}"
                " kind=0 version=1 packages=1 addons=0 standalone=0")
    return image, identity


class ZstdFixtureCodec:
    """Independent host libzstd encoder, not the runtime's NX decoder."""
    @staticmethod
    def compress(data):
        lib = ctypes.CDLL("libzstd.so.1")
        lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
        lib.ZSTD_compressBound.restype = ctypes.c_size_t
        lib.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        lib.ZSTD_compress.restype = ctypes.c_size_t
        lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
        lib.ZSTD_isError.restype = ctypes.c_uint
        capacity = lib.ZSTD_compressBound(len(data))
        dst = ctypes.create_string_buffer(capacity)
        src = ctypes.create_string_buffer(data)
        size = lib.ZSTD_compress(dst, capacity, src, len(data), 3)
        if lib.ZSTD_isError(size) or not 0 < size <= capacity:
            raise ValueError("NX fixture Zstandard encoding failed")
        result = dst.raw[:size]
        if not result.startswith(b"\x28\xb5\x2f\xfd"):
            raise ValueError("NX encoder did not produce a Zstandard frame")
        return result


def nx_fixture(main, npdm, root, *, compress=False):
    """Use the pinned upstream writer with RAW or independent Zstandard blocks."""
    revision = "5945353a297884108240dd496ad00462961942a4"
    expected_blob = "233281ea756c6fac67bcb22be1bd305a666ef28f"
    url = ("https://raw.githubusercontent.com/fab918/nxformat/" + revision
           + "/tests/conformance/build_fixtures.py")
    with urllib.request.urlopen(url, timeout=30) as response:
        source = response.read(128 * 1024 + 1)
    if len(source) > 128 * 1024:
        raise ValueError("NX fixture generator exceeds bound")
    blob = hashlib.sha1(b"blob " + str(len(source)).encode() + b"\0" + source).hexdigest()
    if blob != expected_blob:
        raise ValueError("Pinned upstream NX fixture generator mismatch")
    # Python 3.12 has no compression.zstd module. Supply only the encoder
    # dependency via system libzstd; the pinned archive writer is unchanged.
    text = source.decode("utf-8")
    dependency = "from compression import zstd\n"
    if text.count(dependency) != 1:
        raise ValueError("Unexpected upstream NX writer import")
    producer = root / "nx-conformance-writer.py"
    producer.write_text(text.replace(dependency, ""),
                        encoding="utf-8")
    assemble = runpy.run_path(str(producer), init_globals={"zstd": ZstdFixtureCodec})["assemble"]
    title, = struct.unpack_from("<Q", npdm, 0x90)
    image = assemble(app_id=title, platform=2, program_ids=[title],
                     directories=[[("exefs", 1, 1), ("romfs", 1, 2)],
                                  [("main", 2, 0), ("main.npdm", 2, 1)],
                                  [("fixture.txt", 2, 2)]],
                     file_bytes=[main, npdm, b"Encore public guest fixture"],
                     snapshots=[{"program": 0, "type": 0, "version": 1, "root": 0}],
                     title="Encore public fixture", publisher=None, compress=compress)
    if not image.startswith(b"NXAR") or image[4096:4100] != b"NXAR":
        raise ValueError("Expected upstream NX archive with two header slots")
    return image


def blz_repeated_section(marker):
    """Encode a bounded synthetic repeated RO marker using backward BLZ."""
    if not 18 <= len(marker) <= 64:
        raise ValueError("Unexpected public KIP marker length")
    raw = marker * 16
    tokens = [(False, bytes((b,))) for b in reversed(marker)]
    remaining = len(raw) - len(marker)
    while remaining:
        count = min(18, remaining)
        if count < 3:
            tokens.extend((False, bytes((raw[i],))) for i in range(remaining-1, -1, -1))
        else:
            tokens.append((True, struct.pack("<H", ((count-3)<<12) | (len(marker)-3))))
        remaining -= count
    groups = []
    for i in range(0, len(tokens), 8):
        group = tokens[i:i+8]
        control = sum(0x80 >> j for j, (compressed, _) in enumerate(group) if compressed)
        groups.append(b"".join(token for _, token in reversed(group)) + bytes((control,)))
    body = b"".join(reversed(groups))
    stored = len(body)+12
    if stored >= len(raw):
        raise ValueError("BLZ fixture did not compress")
    return raw, body + struct.pack("<III", stored, 12, len(raw)-stored)


def kip_fixture(image, blz=False):
    """Repackage only the public AArch64 code and its synthetic data into KIP1."""
    if len(image) < 0x100 or image[:4] != b"NSO0" or struct.unpack_from("<I", image, 0xC)[0]:
        raise ValueError("Expected original uncompressed NSO")
    header = bytearray(0x100)
    struct.pack_into("<4s12sQIBBBB", header, 0, b"KIP1", b"EncoreTest",
                     0, 0, 0x2c, 0, 0, 0x18)
    payload = bytearray()
    bss_size = 0
    data_end = 0
    for i in range(3):
        file_offset, address, size, attr = struct.unpack_from("<IIII", image, 0x10 + i*16)
        stored, = struct.unpack_from("<I", image, 0x60 + i*4)
        if (address != i*0x1000 or not 0 < size <= 0x1000 or stored != size
                or file_offset < 0x100 or file_offset + size > len(image)):
            raise ValueError("Unexpected public NSO segment geometry for KIP")
        segment = image[file_offset:file_offset + size]
        if blz and i == 1:
            raw, segment = blz_repeated_section(segment)
            size = len(raw)
            header[0x1f] |= 1 << i
        struct.pack_into("<IIII", header, 0x20 + i*16, address, size, len(segment),
                         0x100000 if i == 1 else 0)
        payload.extend(segment)
        if i == 2:
            data_end = (address + size + 0xfff) & ~0xfff
            bss_size = attr
    if bss_size != 0x1000:
        raise ValueError("Unexpected public NSO BSS")
    struct.pack_into("<IIII", header, 0x50, data_end, bss_size, 0, 0)
    # This is an application-path homebrew fixture, not a firmware sysmodule.
    # KIP loader currently applies its existing default process capabilities.
    struct.pack_into("<32I", header, 0x80, *([0xffffffff] * 32))
    return bytes(header + payload)


def qualify_exefs(engine, out, data, binary, receipt, case):
    started = time.monotonic()
    log = out / (EXEFS_ID + ".log")
    case["variants"] = {}
    try:
        if provenance(engine) != data["source_pair"] or digest(binary) != receipt["binary_sha256"]:
            raise ValueError("source pair or runtime changed before ExeFS test")
        with tempfile.TemporaryDirectory(prefix="encore-exefs-guest-") as tmp:
            root = Path(tmp)
            nso = root / "public" / "hello.nso"
            exefs = root / "exefs"
            run_logged([sys.executable, "-B", str(engine/"tools/ns2/build_public_nso_fixture.py"),
                        "--output", str(nso)], engine, log, log, 90)
            run_logged([sys.executable, "-B", str(engine/"tools/ns2/build_public_exefs_fixture.py"),
                        "--nso", str(nso), "--output-dir", str(exefs)], engine, log, log, 30)
            original = (exefs/"main").read_bytes()
            npdm = (exefs/"main.npdm").read_bytes()
            compressed = lz4_nso(original)
            compressed_dir = root / "compressed-exefs"
            compressed_dir.mkdir()
            (compressed_dir/"main").write_bytes(compressed)
            (compressed_dir/"main.npdm").write_bytes(npdm)
            nsp = root / "compressed.nsp"
            nsp.write_bytes(extracted_nsp(compressed, npdm))
            case["fixture_sha256"] = digest(exefs/"main")
            failures = []
            standalone = root / "standalone.nso"
            standalone.write_bytes(compressed)
            variants = [("plain-exefs", exefs/"main"), ("lz4-exefs", compressed_dir/"main"),
                        ("lz4-nsp", nsp), ("lz4-standalone-nso", standalone)]
            # These are routing witnesses, NOT encrypted/decrypted NCA or NCZ
            # tests. Only synthetic PFS0 containing the public ExeFS is used.
            for extension in ("dnsp", "nsz", "xcz"):
                alias = root / ("public." + extension)
                alias.write_bytes(nsp.read_bytes())
                variants.append(("pfs0-alias-" + extension, alias))
            try:
                zbic = zbic_nso(original, engine, root, log)
                zbic_dir = root / "zbic-exefs-input"
                zbic_dir.mkdir()
                (zbic_dir/"main").write_bytes(zbic)
                (zbic_dir/"main.npdm").write_bytes(npdm)
                variants.append(("zbic-exefs", zbic_dir/"main"))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                case["variants"]["zbic-exefs"] = {"status": "FAIL", "reason": str(exc)[:500]}
                failures.append("zbic-exefs preparation: " + str(exc)[:500])
            nup_identity = None
            try:
                nup = root / "public.nup"
                image, nup_identity = nup_fixture(engine, compressed, npdm)
                nup.write_bytes(image)
                variants.append(("lz4-nup", nup))
            except (OSError, ValueError, KeyError, AssertionError, struct.error) as exc:
                case["variants"]["lz4-nup"] = {"status": "FAIL", "reason": str(exc)[:500]}
                failures.append("lz4-nup preparation: " + str(exc)[:500])
            for label, filename, prepare in (
                ("lz4-nx-tree", "public.nx", lambda: nx_fixture(compressed, npdm, root)),
                ("zstd-nx-tree", "public-zstd.nx", lambda: nx_fixture(compressed, npdm, root, compress=True)),
                ("plain-kip", "public.kip", lambda: kip_fixture(original)),
                ("blz-kip", "public-blz.kip", lambda: kip_fixture(original, blz=True)),
            ):
                try:
                    path = root / filename
                    path.write_bytes(prepare())
                    variants.append((label, path))
                except (OSError, ValueError, KeyError, AssertionError, struct.error) as exc:
                    case["variants"][label] = {"status": "FAIL", "reason": str(exc)[:500]}
                    failures.append(label + " preparation: " + str(exc)[:500])
            try:
                service_image, service_meta = services_exefs(
                    (engine/"build/fixture/core-homebrew.nro").read_bytes(), npdm)
                service_dir = root / "ns2-services-exefs"
                service_dir.mkdir()
                (service_dir/"main").write_bytes(lz4_nso(service_image))
                (service_dir/"main.npdm").write_bytes(service_meta)
                variants.append(("ns2-lz4-services", service_dir/"main"))
            except (OSError, ValueError, struct.error) as exc:
                case["variants"]["ns2-lz4-services"] = {"status": "FAIL", "reason": str(exc)[:500]}
                failures.append("ns2-lz4-services preparation: " + str(exc)[:500])
            try:
                integration_image, integration_meta = services_exefs(
                    (engine/"build/fixture/core-integration.nro").read_bytes(), npdm, integration=True)
                integration_dir = root / "ns2-integration-exefs"
                integration_dir.mkdir()
                (integration_dir/"main").write_bytes(lz4_nso(integration_image))
                (integration_dir/"main.npdm").write_bytes(integration_meta)
                variants.append(("ns2-lz4-integration", integration_dir/"main"))
            except (OSError, ValueError, struct.error) as exc:
                case["variants"]["ns2-lz4-integration"] = {"status": "FAIL", "reason": str(exc)[:500]}
                failures.append("ns2-lz4-integration preparation: " + str(exc)[:500])
            for label, path in variants:
                work = root / label
                work.mkdir()
                (work/"user").mkdir()
                item = {"sha256": digest(path), "status": "FAIL"}
                case["variants"][label] = item
                with log.open("a", encoding="utf-8") as dst:
                    dst.write("\n--- " + label + " ---\n")
                    dst.write("Input SHA-256: " + item["sha256"] + "\n")
                    meta_path = path.parent/"main.npdm"
                    dst.write("NPDM SHA-256: " + digest(meta_path if meta_path.is_file() else exefs/"main.npdm") + "\n")
                result = work/"result.tsv"
                stderr = work/"stderr.log"
                guest_log = work/"user/log/eden_log.txt"
                args = [str(binary), str(path), "--game"]
                try:
                    try:
                        run_logged(args, work, result, stderr, 90)
                    except subprocess.CalledProcessError as exc:
                        diagnose_sigsegv(args, log, exc)
                        raise
                    stderr_text = stderr.read_text()
                    guest_text = guest_log.read_text()
                    validate_exefs_receipt(result.read_text(), stderr_text, guest_text,
                                           standalone=label in ("lz4-standalone-nso", "plain-kip", "blz-kip"),
                                           services=label in ("ns2-lz4-services", "ns2-lz4-integration"))
                    if label == "ns2-lz4-integration":
                        # Reuse the engine's exact behavioural oracle, not merely
                        # marker presence. A failed assertion stays a failed variant.
                        validate = runpy.run_path(str(engine/"headless/check.py"))["integration"]
                        try:
                            validate(guest_text, 1)
                        except AssertionError as exc:
                            raise ValueError("NS2 integration oracle failed: " + str(exc)) from exc
                    expected_route = {
                        "lz4-standalone-nso": "kind=nso manual_nca=not_applicable",
                        "lz4-nup": "kind=nup manual_nca=not_applicable romfs=loader_owned",
                        "plain-kip": "kind=kip manual_nca=not_applicable",
                        "blz-kip": "kind=kip manual_nca=not_applicable",
                    }.get(label)
                    if expected_route is not None:
                        routes = [line.split("EDEN_CONTENT_PATH ", 1)[1].strip()
                                  for line in stderr_text.splitlines()
                                  if "EDEN_CONTENT_PATH " in line]
                        if routes != [expected_route]:
                            raise ValueError("Unexpected content-provider route: " + repr(routes))
                    if label in ("lz4-nx-tree", "zstd-nx-tree"):
                        title, = struct.unpack_from("<Q", npdm, 0x90)
                        if not any(f"EDEN_EXEFS_GENERATION title={title:016x} " in line
                                   for line in guest_log.read_text().splitlines()):
                            raise ValueError("NX executable NPDM identity not confirmed")
                    if label == "lz4-nup":
                        identities = [line for line in stderr_text.splitlines()
                                      if line.startswith("EDEN_NUP_CONTENT_ID ")]
                        if identities != [nup_identity]:
                            raise ValueError("Missing or incorrect real NUP loader identity")
                    item["status"] = "PASS"
                    if label.startswith("pfs0-alias-"):
                        item["reason"] = "Synthetic PFS0 extension routing and guest exit only; no NCA/NCZ or HFS0 proof."
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    item["status"] = "TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "FAIL"
                    item["reason"] = str(exc)[:500]
                    failures.append(label + ": " + item["reason"])
                finally:
                    with log.open("ab") as dst:
                        for evidence in (result, stderr, guest_log):
                            if evidence.is_file():
                                dst.write(("\n--- " + evidence.name + " ---\n").encode())
                                with evidence.open("rb") as src:
                                    dst.write(src.read(2_000_000))
        if provenance(engine) != data["source_pair"] or digest(binary) != receipt["binary_sha256"]:
            raise ValueError("source pair or runtime changed during ExeFS test")
        if failures:
            raise ValueError("; ".join(failures))
        case.update(status="PASS", reason="Public NSO executed via real plain ExeFS, LZ4 ExeFS, LZ4 NSP/PFS0, standalone LZ4 NSO, ZBIC ExeFS, LZ4 NUP, NX extracted tree, standalone KIP and KIP with BLZ RO section, NS2 LZ4 ExeFS timer/sync/SM/FS fixture, Zstandard NX and NS2 memory/FP/multicore integration plus synthetic PFS0 DNSP/NSZ/XCZ aliases (15/15; no NCA/NCZ/HFS0 proof for aliases); expected NS1/NS2 KProcess classification, guest debug output and clean exit verified; no GPU or retail game proof",
                    seconds=round(time.monotonic()-started, 2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        case.update(status="TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "FAIL",
                    reason=str(exc)[:500], seconds=round(time.monotonic()-started, 2))


# The host frontend selects RendererBackend::Null. Its run-begin marker is
# emitted BEFORE system.Run(), not proof of even one executed guest instruction.
GAME_PREFIX = ["session_start", "core_constructed", "core_initialized",
               "game_loaded", "cpu_manager_ready"]

def classify_game_observation(result, stderr, guest_log, outcome, *, expected_generation="NS1"):
    if expected_generation not in ("NS1", "NS2"):
        raise ValueError("Invalid expected guest generation")
    lines = lifecycle_receipt(result).splitlines()
    expected = [stage + "\tPASS" for stage in GAME_PREFIX]
    reached = (lines[:len(expected)] == expected
               and "EDEN_BOOT_STAGE stage=guest_run_begin" in stderr.splitlines())
    generation = observed_process_generation(stderr)
    clean = bool(guest_log.strip()) and "<Critical>" not in guest_log
    complete = expected + [stage + "\tPASS" for stage in
                           ("guest_exit_callback", "core_shutdown", "core_destroyed",
                            "HEADLESS_COMPLETE")]
    note = "; KProcess=" + generation + "; null renderer, no frame/gameplay proof"
    explicit_failure = ("<Critical>" in guest_log or
                        any(line.endswith("\tFAIL") or line.startswith("guest_fault\t")
                            for line in lines))
    if explicit_failure:
        return "FAIL", "Explicit guest fault or failed lifecycle stage" + note
    if generation != "UNKNOWN" and generation != expected_generation:
        return "FAIL", f"Wrong guest process generation; expected {expected_generation}" + note
    if outcome == "exit" and reached and lines == complete and clean and generation == expected_generation:
        return "PASS", "Guest exit callback and clean lifecycle verified" + note
    if outcome == "deadline" and reached and clean and generation == expected_generation:
        if lines == expected:
            return "BLOCKED", "Reached run dispatch before observation deadline; actual guest execution not established; process stopped externally" + note
        return "TIMEOUT", "Lifecycle advanced past run dispatch but did not exit before deadline" + note
    if outcome == "deadline":
        return "TIMEOUT", "Observation deadline without clean run-dispatch evidence" + note
    return "FAIL", "Runtime exited without verified guest exit and clean lifecycle" + note


def observed_process_generation(stderr):
    generations = [line for line in stderr.splitlines()
                   if line.startswith("EDEN_HOST_PROCESS_GENERATION ")]
    return {"EDEN_HOST_PROCESS_GENERATION switch2=0": "NS1",
            "EDEN_HOST_PROCESS_GENERATION switch2=1": "NS2"}.get(
                generations[0], "UNKNOWN") if len(generations) == 1 else "UNKNOWN"





def read_host_input_receipts(path: Path, marker: bytes, *,
                             max_bytes: int = 16 * 1024 * 1024,
                             max_lines: int = 32) -> str:
    """Scan both bounded log streams for late receipts, never a 2 MiB prefix.

    Keep original lines so downstream parsing and duplicate/rising-edge
    rejection remain unchanged. Reject oversized/unbounded evidence rather
    than mistaking a truncated log for proof that an input was never emitted.
    """
    if not path.is_file() or path.is_symlink():
        raise ValueError("Host input receipt log missing or unsafe")
    if path.stat().st_size > max_bytes:
        raise ValueError("Host input receipt log exceeds bounded evidence budget")
    receipts = []
    with path.open("rb") as stream:
        for line in stream:
            if marker in line:
                if len(receipts) >= max_lines:
                    raise ValueError("Unbounded host input receipt lines")
                receipts.append(line.decode("utf-8", errors="replace"))
    return "".join(receipts)


def ns2_host_pad_stimulus_receipt(stderr_text, guest_log_text, *, profile="confirm"):
    """Audit the original host PadRead -> guest NPad publication, not gameplay."""
    expected = {
        "confirm": {1: "plus", 2: "a", 3: "a"},
        "gameplay": {1: "a", 2: "up", 3: "right"},
        "menu-gameplay": {1: "a", 2: "a", 3: "a", 4: "up"},
        "menu-four": {1: "a", 2: "a", 3: "a", 4: "a"},
        "menu-five": {1: "a", 2: "a", 3: "a", 4: "a", 5: "a"},
    }
    if profile not in expected:
        raise ValueError("Unreviewed host pad input profile")
    mock = re.findall(
        r"^EDEN_HOST_PAD_STIMULUS stage=mock_read step=(\d+) button=([a-z]+)$",
        stderr_text, re.MULTILINE)
    published = re.findall(
        r"EDEN_HOST_GUEST_HID_EDGE buttons=([0-9A-Fa-f]{16})"
        r" rising=([0-9A-Fa-f]{16}) sample=(\d+) wrote=(true|false|1|0)",
        guest_log_text)
    if len({step for step, _ in mock}) != len(mock):
        raise ValueError("Duplicated mock pad stimulus step")
    if len(mock) > len(expected[profile]) or len(published) > (
            5 if profile == "menu-five" else 4):
        raise ValueError("Unbounded native pad input receipts")
    if any(int(step) not in expected[profile] or
           expected[profile][int(step)] != button
           for step, button in mock):
        raise ValueError("Unexpected native pad input stimulus")
    events = []
    for buttons, rising, sample, wrote in published:
        if int(rising, 16) == 0 or int(buttons, 16) & int(rising, 16) != int(rising, 16):
            raise ValueError("Invalid native guest NPad button publication")
        events.append({"guest_buttons": buttons, "rising": rising,
                       "sample": int(sample), "first_applet_written": wrote in ("true", "1")})
    return {
        "mock_read_steps": [int(step) for step, _ in mock],
        "guest_hid_edges": events,
        "boundary": ("GUEST_NPAD_PUBLISHED" if events else
                     "MOCK_ONLY" if mock else "NO_PAD_STIMULUS"),
        "qualification": "INPUT PATH ONLY; not game consumption, frame or gameplay proof",
    }


def ns2_first_low_guest_read(log_text):
    """First unresolvable guest read, attributed to the executing A64 JIT PC.

    Capture is bounded and does not qualify a screenshot or identify a
    corrupted register's producer. The original guest runtime must supply it.
    """
    pattern = (r"EDEN_GUEST_FIRST_UNMAPPED_READ core=(\d+)"
               r" pc=(0x[0-9a-f]+) lr=(0x[0-9a-f]+) sp=(0x[0-9a-f]+)"
               r" address=(0x[0-9a-f]+) bytes=(\d+)")
    rows = list(re.finditer(pattern, log_text))
    if len(rows) > 1:
        raise ValueError("Duplicated first low guest fault receipt")
    if not rows:
        return None
    match = rows[0]
    core = int(match[1])
    address = int(match[5], 16)
    width = int(match[6])
    if core >= 6 or address >= 4096 or width != 8:
        raise ValueError("Invalid first low guest fault receipt")
    return {
        "core": core,
        "guest_pc": match[2],
        "link_register": match[3],
        "stack_pointer": match[4],
        "fault_address": match[5],
        "bytes": width,
        "qualification": "FIRST CPU MEMORY FAULT ONLY; not the corrupt pointer's proven producer",
    }


def ns2_unverified_capture_history(stderr):
    """Report already completed screenshot writes, never infer guest gameplay."""
    writes = re.findall(
        r"^EDEN_HOST_FRAME stage=unverified_frame_saved success=([01])$",
        stderr, re.MULTILINE)
    if len(writes) > 24:
        raise ValueError("Unbounded native screenshot receipts")
    successful = writes.count("1")
    return {
        "successful_readbacks": successful,
        "late_rgb_readback_replaced_initial": successful > 1,
        "qualification": "DIAGNOSTIC ONLY; not guest gameplay or lifecycle proof",
    }


def ns2_gpu_image_boundary(stderr):
    """Classify the *guest RT before VI2*; no screenshot or gameplay certification.

    This is derived from the existing Vulkan host trace, not from guessed
    pixels in CPU GMMU memory. Return no evidence when the compositor never
    reached the producer-image readback (e.g. deadlock or unsupported format).
    """
    pattern = (r"^EDEN_HOST_GPU_SOURCE stage=pre_vi2_readback visit=(1|4|120)"
               r" width=(\d+) height=(\d+) pixels=(\d+)"
               r" different=(\d+) first=([0-9a-f]{2}):([0-9a-f]{2}):"
               r"([0-9a-f]{2}):([0-9a-f]{2})"
               r" format=(\d+) rgb_valid=([01]) alpha_valid=([01])"
               r" rgb_diff=(\d+) alpha_diff=(\d+)"
               r" rgb_nonzero=(\d+) alpha_nonzero=(\d+)$")
    # Full-pixel variation can be caused entirely by alpha. Only a
    # supported unpacked RGB8 format may certify variation in color data.
    # Neither fact qualifies an actual frame captured after VI2.
    result = []
    observed = set()
    for match in re.finditer(pattern, stderr, re.MULTILINE):
        visit, width, height, pixels, different = (int(match[i]) for i in range(1, 6))
        fmt, rgb_valid, alpha_valid, rgb_diff, alpha_diff, rgb_nonzero, alpha_nonzero = (
            int(match[i]) for i in range(10, 17))
        if (visit in observed or width == 0 or height == 0 or
                pixels != width * height or different > pixels or
                rgb_diff > pixels or alpha_diff > pixels or
                rgb_nonzero > pixels or alpha_nonzero > pixels or
                (not rgb_valid and (rgb_diff or rgb_nonzero)) or
                (not alpha_valid and (alpha_diff or alpha_nonzero)) or
                (alpha_valid and not rgb_valid)):
            raise ValueError("Invalid/duplicate NS2 GPU source readback receipt")
        observed.add(visit)
        result.append({
            "layer_visit": visit, "width": width, "height": height,
            "pixels": pixels, "different_from_first_pixel": different,
            "source_image": "NONUNIFORM" if different else "UNIFORM",
            "first_pixel_raw": ":".join(match.groups()[5:9]),
            "pixel_format": fmt,
            "rgb_image": ("UNKNOWN" if not rgb_valid else
                          "NONUNIFORM" if rgb_diff else "UNIFORM"),
            "alpha_image": ("UNKNOWN" if not alpha_valid else
                            "NONUNIFORM" if alpha_diff else "UNIFORM"),
            "rgb_different_from_first": rgb_diff if rgb_valid else None,
            "alpha_different_from_first": alpha_diff if alpha_valid else None,
            "rgb_nonzero_pixels": rgb_nonzero if rgb_valid else None,
            "alpha_nonzero_pixels": alpha_nonzero if alpha_valid else None,
            "qualification": "GPU-SOURCE DIAGNOSTIC ONLY; not a rendered guest frame",
        })
    return result



def ns2_gpu_tic_resolution(stderr):
    """Report actual Vulkan image-view resolution, not shader declarations.

    Native tracing samples at most twelve early draw configurations. A NULL
    view identifies a missing sampled resource at that draw; it does not
    establish why the guest TIC is invalid or predict the next game frame.
    """
    pattern = (r"^EDEN_HOST_GPU_TIC stage=resolved pipeline=([0-9a-f]{16})"
               r" descriptors=(\d+) null=(\d+) first_index=(\d+)"
               r" first_view=(\d+) first_sampler=(\d+)"
               r" tic_limit=(\d+) tsc_limit=(\d+)$")
    rows = []
    for match in re.finditer(pattern, stderr, re.MULTILINE):
        pipeline = match[1]
        total, null, tic, view, sampler, tic_limit, tsc_limit = (
            int(match[i]) for i in range(2, 9))
        if total <= 0 or null > total or tic > tic_limit:
            raise ValueError("Invalid native graphics TIC resolution receipt")
        rows.append({
            "pipeline_hash": pipeline,
            "image_view_descriptors": total,
            "null_image_views": null,
            "first_tic_index": tic,
            "first_image_view": view,
            "first_sampler": sampler,
            "resolution": "ALL_NULL" if null == total else
                          "PARTIAL_NULL" if null else "ALL_RESOLVED",
            "qualification": "GPU TIC DIAGNOSTIC ONLY; not rendered guest pixels",
        })
        if len(rows) > 12:
            raise ValueError("Unbounded native graphics TIC receipts")
    return rows


def ns2_gpu_draw_coverage(stderr):
    """Report exact Vulkan occlusion query results, not pipeline admission.

    The native renderer only probes the first two guest draws when its own
    Z-pass counter is disabled. A missing receipt is UNKNOWN, never zero.
    """
    pattern = r"^EDEN_HOST_GPU_OCCLUSION stage=draw_complete status=(-?\d+) samples=(\d+)$"
    rows = []
    for match in re.finditer(pattern, stderr, re.MULTILINE):
        status, samples = int(match[1]), int(match[2])
        rows.append({
            "status": status, "samples": samples,
            "coverage": "UNKNOWN" if status != 0 else
                        "POSITIVE" if samples > 0 else "ZERO",
            "qualification": "GPU OCCLUSION DIAGNOSTIC ONLY; not guest pixel proof",
        })
    if len(rows) > 2:
        raise ValueError("Unbounded native GPU occlusion probe receipts")
    return rows


def validate_vulkan_frame(result, stderr, guest_log, image, *, expected_generation="NS1"):
    if expected_generation not in ("NS1", "NS2"):
        raise ValueError("Invalid expected guest generation")
    generation = observed_process_generation(stderr)
    if generation != expected_generation:
        raise ValueError(f"Vulkan capture KProcess={generation}; expected {expected_generation}")
    if expected_generation == "NS2":
        # An NS2 startup logo/clear is not a qualified guest frame merely
        # because it has pixels. Require the ORIGINAL renderer's bounded
        # steady-composition receipt, not a TestBench-assumed delay.
        steady = re.findall(
            r"^EDEN_HOST_FRAME stage=ns2_steady_frame frames=(\d+) age_ms=(\d+) nonuniform=([01])$",
            stderr, re.MULTILINE)
        if (len(steady) != 1 or int(steady[0][0]) < 30 or
                int(steady[0][1]) < 10_000 or steady[0][2] != "1"):
            raise ValueError("NS2 screenshot lacks sustained post-startup presentation proof")
    # A rendered image alone cannot establish provenance or a clean shutdown.
    # The memory summary is emitted by the selected Vulkan device owner.
    lines = [line for line in lifecycle_receipt(result).splitlines()
             if not re.fullmatch(
                 r"EDEN_VULKAN_MEMORY integrated=[01] heaps=\d+ local=\d+ initial_usage=\d+ device_access=\d+ capacity=\d+", line)]
    expected = [s + "\tPASS" for s in GAME_PREFIX]
    tail = [s + "\tPASS" for s in ("core_shutdown", "core_destroyed", "HEADLESS_COMPLETE")]
    if (lines not in (expected + ["game_capture_shutdown\tPASS"] + tail,
                      expected + ["guest_exit_callback\tPASS"] + tail)
            or "<Critical>" in guest_log
            or "EDEN_BOOT_STAGE stage=guest_run_begin" not in stderr.splitlines()):
        raise ValueError(f"No verified {expected_generation} capture lifecycle")
    if not any("Render.Vulkan" in l and
               ("llvmpipe" in l.lower() or "lavapipe" in l.lower())
               for l in guest_log.splitlines()):
        raise ValueError("Actual Mesa software Vulkan device not confirmed")
    if not qualifies_frame(image):
        raise ValueError(
            "Captured frame missing, truncated, uniform or near-flat "
            "(clear/dither is not verified game imagery)")


NS2_GRAPH_OWNERS = (
    "core/hle/service/am/service/self_controller.cpp",
    "core/hle/service/am/service/graphics_supervisor.cpp",
    "core/hle/service/am/service/gpu_session.cpp",
    "core/hle/service/am/service/gpu_worker.cpp",
    "core/hle/service/am/service/gpu_worker_shared.cpp",
    "core/hle/service/am/service/graphics_video_decoder_session.cpp",
    "video_core/host1x/nx2_video_decoder.cpp",
    # Presentation is a joined contract: authenticate the exact compiled
    # consumer and decoder as well as the GSV service that produces frames.
    "core/hle/service/nvdrv/devices/nvdisp_disp0.cpp",
    "core/hle/service/nvnflinger/hardware_composer.cpp",
    "video_core/gpu_vulkan.cpp",
    "video_core/textures/decoders.cpp",
    # Source identity alone is insufficient: these owners must actually
    # compile the portable NS2 runtime branches rather than legacy behavior.
    "common/cpu_features.cpp",
    "core/core_timing.cpp",
    "core/arm/dynarmic/g11/arm_dynarmic_64_host_normal.cpp",
    "core/loader/nro.cpp",
    "core/loader/deconstructed_rom_directory.cpp",
    "core/hle/service/os/process.cpp",
    "video_core/memory_manager.cpp",
    # This compositor now owns the GPU-retirement receipt that protects
    # guest GraphicBuffers from early VI2 buffer-queue reuse.
    "video_core/renderer_vulkan/renderer_vulkan.cpp",
    # Native Ampere shader translation must compile in the same Linux Vulkan
    # source graph WITH the host trace definition; otherwise all shader ids
    # silently disappear and a Maxwell fallback can escape attribution.
    # The same active texture uploader must be compiled for both generations:
    # its UnswizzleImage call now passes the channel's Ampere/Maxwell GOB mode.
    "video_core/texture_cache/util.cpp",
    "video_core/renderer_vulkan/vk_graphics_pipeline.cpp",
    "video_core/renderer_vulkan/vk_pipeline_cache.cpp",
    "video_core/renderer_vulkan/present/layer.cpp",
)

NS2_GRAPH_REQUIRED_DEFINITIONS = {
    "common/cpu_features.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "core/core_timing.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "core/arm/dynarmic/g11/arm_dynarmic_64_host_normal.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "core/loader/nro.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "core/loader/deconstructed_rom_directory.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "core/hle/service/os/process.cpp": ("-DEDEN_NS2_PROCESS_RUN_GUARD=1",),
    "video_core/memory_manager.cpp": ("-DEDEN_NS2_GPU_RANGE_BATCH=1",),
    "video_core/gpu_vulkan.cpp": ("-DEDEN_NS2_GUEST_COUNTER=1",),
    "video_core/renderer_vulkan/vk_graphics_pipeline.cpp": ("-DEDEN_HOST_FRAME_TRACE=1",),
    "video_core/renderer_vulkan/vk_pipeline_cache.cpp": (
        "-DEDEN_HOST_VULKAN=1", "-DEDEN_HOST_FRAME_TRACE=1"),
}

def require_ns2_graph(graph):
    for owner in NS2_GRAPH_OWNERS:
        selected = [row for row in graph
                    if ("/" + str(row.get("file", "")).replace("\\", "/")).endswith("/" + owner)]
        if len(selected) != 1:
            raise ValueError(f"NS2 Linux graphics owner {owner}: expected one compile unit, got {len(selected)}")
        args = selected[0].get("arguments") or shlex.split(selected[0]["command"])
        if any(arg == "-DPS5_NATIVE" or arg.startswith("-DPS5_NATIVE=") for arg in args):
            raise ValueError(f"NS2 Linux graphics owner incorrectly uses PS5_NATIVE: {owner}")
        if owner == NS2_GRAPH_OWNERS[0] and "-DEDEN_HOST_GSV=1" not in args:
            raise ValueError("NS2 Linux SelfController does not activate the real GSV session")
        for definition in NS2_GRAPH_REQUIRED_DEFINITIONS.get(owner, ()):
            if definition not in args:
                raise ValueError(f"NS2 Linux owner {owner} lacks {definition}")

def capture_first_low_guest_callee(guest_log, executable, output, case_id):
    """Copy only two bounded, authenticated NRO code windows for a failed guest write.

    The A64 Linux JIT reports its block PC, the NRO entry and the preceding
    BL word. Validate that BL against the original input bytes before inferring
    a guest callee: mismatched generated code is evidence, not a license to
    guess an allocation function. This never changes the guest or outcome.
    """
    if not guest_log.is_file() or not executable.is_file():
        return None
    with guest_log.open("rb") as stream:
        window = stream.read(1024 * 1024).decode("utf-8", errors="replace")
    match = re.search(
        r"EDEN_GUEST_LOW_WRITE_CODE entry=(0x[0-9a-f]+) "
        r"pc_offset=(0x[0-9a-f]+) [^\\n]*?m12=(0x[0-9a-f]+)", window)
    if not match:
        return None
    entry, pc_offset, branch = (int(value, 16) for value in match.groups())
    call_offset = pc_offset - 12
    if call_offset < 0 or call_offset > executable.stat().st_size - 4:
        return {"error": "Reported PC outside authenticated NRO file", "pc_offset": pc_offset}
    with executable.open("rb") as stream:
        stream.seek(call_offset)
        source_word = int.from_bytes(stream.read(4), "little")
    if branch != source_word or (branch & 0xfc000000) != 0x94000000:
        return {"error": "Guest BL does not match authenticated NRO text",
                "pc_offset": pc_offset, "log_bl": hex(branch), "input_word": hex(source_word)}
    imm26 = branch & 0x03ffffff
    signed_imm26 = imm26 - (1 << 26) if imm26 & (1 << 25) else imm26
    target_offset = call_offset + signed_imm26 * 4
    if target_offset < 0 or target_offset > executable.stat().st_size - 4:
        return {"error": "BL target outside NRO", "target_offset": target_offset}
    # A64 import stubs commonly load an authenticated GOT slot and tail
    # branch to an implementation. Follow that SINGLE branch in the same NRO,
    # rather than replaying another game or guessing the library symbol.
    branch_implementation_offset = None
    with executable.open("rb") as stream:
        stream.seek(target_offset)
        thunk = stream.read(32)
    for i in range(0, len(thunk) - 3, 4):
        word = int.from_bytes(thunk[i:i + 4], "little")
        if (word & 0xfc000000) == 0x14000000:
            imm26 = word & 0x03ffffff
            signed = imm26 - (1 << 26) if imm26 & (1 << 25) else imm26
            proposed = target_offset + i + signed * 4
            if 0 <= proposed <= executable.stat().st_size - 4:
                branch_implementation_offset = proposed
            break
    # The first branch is itself frequently a one-instruction PLT veneer.
    # Inspect the real function body in the same authenticated NRO; a bounded
    # source window is much cheaper than rerunning the whole six-game pool.
    body_offset = None
    if branch_implementation_offset is not None:
        with executable.open("rb") as stream:
            stream.seek(branch_implementation_offset)
            word = int.from_bytes(stream.read(4), "little")
        if (word & 0xfc000000) == 0x14000000:
            imm26 = word & 0x03ffffff
            signed = imm26 - (1 << 26) if imm26 & (1 << 25) else imm26
            proposed = branch_implementation_offset + signed * 4
            if 0 <= proposed <= executable.stat().st_size - 4:
                body_offset = proposed
    centers = [("caller", call_offset), ("callee", target_offset)]
    if branch_implementation_offset is not None:
        centers.append(("branch_implementation", branch_implementation_offset))
    if body_offset is not None:
        centers.append(("implementation_body", body_offset))
    windows = {}
    with executable.open("rb") as stream:
        for label, center in centers:
            offset = max(0, center - (256 if label == "implementation_body" else 64)) & ~3
            length = min(8192 if label == "implementation_body" else 512,
                         executable.stat().st_size - offset)
            stream.seek(offset)
            raw = stream.read(length)
            destination = output / f"{case_id}-first-low-{label}-a64.bin"
            destination.write_bytes(raw)
            windows[label] = {
                "file": destination.name, "start_offset": hex(offset),
                "center_offset": hex(center), "sha256": hashlib.sha256(raw).hexdigest(),
                "words_at_center": [hex(int.from_bytes(raw[i:i + 4], "little"))
                    for i in range(center - offset, min(center - offset + 64, len(raw) - 3), 4)],
            }
    return {"entry": hex(entry), "pc_offset": hex(pc_offset),
            "branch": hex(branch), "call_offset": hex(call_offset),
            "target_offset": hex(target_offset),
            "branch_implementation_offset": (hex(branch_implementation_offset)
                if branch_implementation_offset is not None else None),
            "body_offset": hex(body_offset) if body_offset is not None else None,
            "windows": windows}



@contextmanager
def _capture_nxlink_stdio(work):
    """Capture genuine libnx stdout/stderr over the normal NXLink TCP protocol.

    TestBench-only, localhost-only, maximum 128 KiB. No guest memory, GPU
    state or oracle is changed. The NRO's existing nxlinkStdio() chooses if
    it connects; missing data is not a successful frame or a crash reason.
    """
    finished = threading.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 28771))
        listener.listen(1)
        listener.settimeout(0.25)

        def collect():
            try:
                while not finished.is_set():
                    try:
                        connection, _ = listener.accept()
                        break
                    except socket.timeout:
                        continue
                else:
                    return
                with connection:
                    connection.settimeout(0.25)
                    with (work / "nxlink-stdio.log").open("wb") as stream:
                        remaining = 128 * 1024
                        while remaining:
                            try:
                                chunk = connection.recv(min(4096, remaining))
                            except socket.timeout:
                                if finished.is_set():
                                    break
                                continue
                            except OSError:
                                break
                            if not chunk:
                                break
                            stream.write(chunk)
                            remaining -= len(chunk)
            except OSError:
                return

        receiver = threading.Thread(target=collect, name="encore-nxlink-stdio", daemon=True)
        receiver.start()
        try:
            yield
        finally:
            finished.set()
            receiver.join(timeout=2)


def validate_progression(stderr, images, final):
    rows = re.findall(r"^EDEN_HOST_FRAME stage=progress_sample index=(\d+) frames=(\d+) age_ms=(\d+)$", stderr, re.MULTILINE)
    if len(rows) != 3 or len(images) != 3:
        raise ValueError("Missing three post-input progression samples")
    points = [tuple(map(int, row)) for row in rows]
    if ([p[0] for p in points] != [1, 2, 3] or points[0] != (1, 0, 0)
            or points[1][1] < 1 or points[1][2] < 5000
            or points[2][1] < max(30, points[1][1]+1)
            or points[2][2] < max(10000, points[1][2]+1)):
        raise ValueError("Insufficient post-input duration or compositor callbacks")
    if any(not qualifies_frame(image) for image in images):
        raise ValueError("Invalid or blank progression image")
    hashes = [hashlib.sha256(image).hexdigest() for image in images]
    if len(set(hashes)) != 3 or final != images[-1]:
        raise ValueError("Repeated progression image or final image mismatch")
    return {"post_input_compositor_callbacks": points[-1][1], "duration_ms": points[-1][2],
            "frame_sha256": hashes, "qualification": "sustained visible host progression; actual game scene and PS5 remain unverified"}


def observe_vulkan_frame(engine, out, data, path, case, *, samples=3, title="2048",
                         guest_args=None, setup=None, expected_generation="NS1", timeout=90,
                         input_probe=False, capture_after_pad=False, nxlink_capture=False,
                         host_players=1, sustained=False):
    if expected_generation not in ("NS1", "NS2"):
        raise ValueError("Invalid expected guest generation")
    if type(host_players) is not int or host_players not in (1, 2):
        raise ValueError("Linux host player fixture must specify one or two real mock pad slots")
    if host_players == 2 and expected_generation != "NS1":
        raise ValueError("Two-player fixture is not qualified for NS2")
    case["host_players"] = host_players
    if input_probe in ("gameplay", "menu-gameplay", "menu-four", "menu-five") and expected_generation != "NS1":
        raise ValueError("NS1 after-splash gameplay probe cannot alter NS2")
    if input_probe == "gameplay-late" and expected_generation != "NS2":
        raise ValueError("Late NS2 gameplay probe requires an NS2 guest")
    if capture_after_pad and not input_probe:
        raise ValueError("Post-input capture requires real host PadRead stimulus")
    if sustained and (samples != 1 or not capture_after_pad):
        raise ValueError("Sustained capture requires one execution and actual input")
    if nxlink_capture and expected_generation != "NS1":
        raise ValueError("NXLink stderr diagnostic requires an NS1 NRO")
    if input_probe:
        case["host_pad_stimulus"] = (
            "Five separated A confirmations through the original host PadRead"
            if input_probe == "menu-five" else
            "Four separated A confirmations through the original host PadRead"
            if input_probe == "menu-four" else
            "Three separated A confirmations followed by held Up through host PadRead"
            if input_probe == "menu-gameplay" else
            "One bounded A/Up/Right host PadRead sequence, avoiding Plus-to-exit"
            if input_probe in ("gameplay", "gameplay-late") else
            "One bounded Plus/A/A mock PadRead sequence; guest reception unverified")
    started = time.monotonic()
    log = out / (case["id"] + ".log")
    binary = engine / "build/headless-host/eden-headless"
    try:
        if provenance(engine) != data["source_pair"] or digest(binary) != data["binary_sha256"]:
            raise ValueError("source pair or runtime changed before Vulkan frame test")
        before = digest(path)
        graph = json.loads((engine/"build/headless-host/compile_commands.json").read_text())
        if sum(str(x.get("file", "")).endswith("/renderer_vulkan/renderer_vulkan.cpp") or
               str(x.get("file", "")) == "renderer_vulkan/renderer_vulkan.cpp" for x in graph) != 1:
            raise ValueError("Canonical portable Vulkan renderer not uniquely compiled")
        if expected_generation == "NS2":
            require_ns2_graph(graph)
        hashes = []
        for sample in range(1, samples + 1):
            with tempfile.TemporaryDirectory(prefix="encore-vulkan-frame-") as tmp:
                work = Path(tmp)
                (work / "user").mkdir()
                launch_path = path
                if setup is not None:
                    staged = setup(work)
                    if staged is not None:
                        launch_path = staged
                        if digest(launch_path) != before:
                            raise ValueError("Staged guest executable differs from verified input")
                elif path.suffix.lower() == ".nro":
                    # Every NRO is a self-contained executable, but libnx's
                    # romfsMountSelf() reopens the *NRO file* through argv[0].
                    # Launching a verified release directly from /tmp makes
                    # NroArgvZero fall back to "homebrew", and FSP then
                    # returns ResultPathNotFound (0x202). Stage the exact
                    # original bytes inside the emulated SDMC instead.
                    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", case["id"]):
                        raise ValueError("Unsafe game ID in SDMC staging")
                    directory = work / "user/sdmc/switch" / case["id"]
                    directory.mkdir(parents=True, exist_ok=True)
                    launch_path = directory / path.name
                    import shutil
                    shutil.copyfile(path, launch_path)
                    if digest(launch_path) != before:
                        raise ValueError("SDMC-staged NRO differs from verified input")
                    case["stage_contract"] = (
                        f"Verified NRO staged at sdmc:/switch/{case['id']}/{path.name}; "
                        "argv[0] resolves to its real guest-readable file; "
                        "embedded RomFS remains unchanged"
                    )
                args = [str(binary), str(launch_path), "--game", "--vulkan"]
                launch_guest_args = guest_args
                if nxlink_capture:
                    # libnx nxlinkSetup consumes the final XXXXXXXX_NXLINK_ argv
                    # element before the game sees argv. 0100007f is 127.0.0.1
                    # in the Switch AArch64 little-endian in_addr representation.
                    launch_guest_args = (guest_args + " " if guest_args else "") + "0100007f_NXLINK_"
                if launch_guest_args is not None:
                    args.extend(("--guest-args", launch_guest_args))
                result, stderr = work/"result.tsv", work/"stderr.log"
                guest_log = work/"user/log/eden_log.txt"
                trace_dir = out/"runtime-traces"/case["id"]/f"capture-{sample}"
                trace = {"capture": sample, "directory": str(trace_dir.relative_to(out))}
                case.setdefault("trace_inventory", []).append(trace)
                try:
                    # A Linux runner can pipe enormous NS2 core dumps to a
                    # stalled helper: all threads enter do_exit and the dumper
                    # remains in anon_pipe_write, masking SIGSEGV as TIMEOUT.
                    # RLIMIT_CORE is ignored for piped core dumps. Disable
                    # dumpability inside the ORIGINAL graphical guest after
                    # execve (an execve resets PR_SET_DUMPABLE). Unlike a
                    # different-process GDB replay, this retains the real
                    # crash exit status; it never qualifies a frame.
                    command = 'exec "$@" >result.tsv 2>stderr.log'
                    if host_players == 2:
                        # Two signed-in mock users drive the normal Pad -> HID
                        # connection path. Only the Linux host shim reads this.
                        command = 'export EDEN_HOST_MOCK_SIGNED_IN_USERS=2; ' + command
                    if input_probe:
                        # Reuse the native Pad -> guest NPad publication path;
                        # a late title-transition witness changes only timing.
                        mode = "confirm-late" if input_probe in ("late", "gameplay-late") else "confirm"
                        command = f'export EDEN_HOST_PAD_STIMULUS={mode}; ' + command
                        if input_probe == "menu-five":
                            command = 'export EDEN_HOST_PAD_GAMEPLAY=menu-five; ' + command
                        elif input_probe == "menu-four":
                            command = 'export EDEN_HOST_PAD_GAMEPLAY=menu-four; ' + command
                        elif input_probe == "menu-gameplay":
                            command = 'export EDEN_HOST_PAD_GAMEPLAY=menu; ' + command
                        elif input_probe in ("gameplay", "gameplay-late"):
                            # Keep the existing guest NPad proof enabled in
                            # vendor; change only the host's test button schedule.
                            command = 'export EDEN_HOST_PAD_GAMEPLAY=1; ' + command
                    if capture_after_pad:
                        # Native host waits for the full selected PadRead sequence
                        # before even requesting the first qualified screenshot.
                        policy = "sustained" if sustained else "confirm"
                        command = f'export EDEN_HOST_CAPTURE_AFTER_PAD_STIMULUS={policy}; ' + command
                    if expected_generation == "NS2":
                        helper = work/"no-core.so"
                        build = subprocess.run(
                            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                             "-shared", "-fPIC",
                             str(Path(__file__).with_name("host_no_core.c")),
                             "-o", str(helper)],
                            capture_output=True, timeout=20)
                        if build.returncode != 0 or not helper.is_file():
                            raise RuntimeError(
                                "Cannot enforce NS2 original-process crash visibility: " +
                                build.stderr.decode(errors="replace")[:200])
                        # Preserve the already-selected bounded pad stimulus.
                        # Replacing the complete shell command here silently
                        # dropped EDEN_HOST_PAD_STIMULUS in all NS2 guests.
                        command = 'export LD_PRELOAD="$PWD/no-core.so"; ' + command
                    # Two real Quake exits left only the VI/kernel owners.
                    # Sample the original process exactly once, at timeout;
                    # do not change game input, GPU flags, or the PASS oracle.
                    # One bounded original-process stack for either authentic
                    # menu-to-gameplay witness if shutdown stalls after capture.
                    # Never attach to a generic or unrelated process.
                    shutdown_debug = input_probe in (
                        "menu-gameplay", "menu-four", "menu-five") and sustained
                    if shutdown_debug:
                        helper = work / "shutdown-debug.so"
                        build = subprocess.run(
                            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                             "-shared", "-fPIC", "-DENCORE_SHUTDOWN_DEBUG=1",
                             str(Path(__file__).with_name("host_no_core.c")),
                             "-o", str(helper)],
                            capture_output=True, timeout=20)
                        if build.returncode == 0 and helper.is_file():
                            command = (f'export ENCORE_SHUTDOWN_DEBUG_PARENT={os.getpid()}; '
                                       'export LD_PRELOAD="$PWD/shutdown-debug.so"; ' + command)
                        # If the helper is unavailable the original run still
                        # has its normal result; GDB may be permitted directly.
                    # The Xvfb wrapper can combine child streams. Redirect
                    # inside that wrapper to preserve strict lifecycle receipts.
                    with (_capture_nxlink_stdio(work) if nxlink_capture else nullcontext()):
                        run_logged(["xvfb-run", "-a", "-s", "-screen 0 1280x720x24",
                                    "sh", "-c", command, "encore-frame", *args],
                                   work, work/"xvfb-stdout.log", work/"xvfb-stderr.log", timeout,
                                   shutdown_debug_binary=binary if shutdown_debug else None)
                    image = work/"host-frame.ppm"
                    if not image.is_file() or image.is_symlink() or image.stat().st_size > 3_000_000:
                        raise ValueError("No bounded completed Vulkan screenshot")
                    pixels = image.read_bytes()
                    stderr_text = stderr.read_text()
                    case["process_generation"] = observed_process_generation(stderr_text)
                    validate_vulkan_frame(result.read_text(), stderr_text, guest_log.read_text(), pixels,
                                          expected_generation=expected_generation)
                    if sustained:
                        images = []
                        for n in range(1, 4):
                            progress = work / f"host-progress-{n}.ppm"
                            if not progress.is_file() or progress.is_symlink() or progress.stat().st_size > 3_000_000:
                                raise ValueError("Missing bounded progression screenshot")
                            images.append(progress.read_bytes())
                        case["sustained_progression"] = validate_progression(stderr_text, images, pixels)
                    if digest(launch_path) != before:
                        raise ValueError("Guest executable changed during Vulkan observation")
                except subprocess.TimeoutExpired:
                    # Prefer the untouched original runtime's task states to
                    # another replay that changes Vulkan/driver scheduling.
                    if expected_generation == "NS2" and not (
                            work / "original-timeout-threads.txt").is_file():
                        trace["replay"] = diagnose_timeout(
                            args, work/"timeout-gdb.log", timeout, setup=setup,
                            trace_dir=trace_dir/"replay")
                    raise  # The diagnostic replay cannot turn a TIMEOUT into PASS.
                except subprocess.CalledProcessError as exc:
                    # Xvfb reports the child SIGSEGV as 139. Debug the actual
                    # emulator, not the wrapper; never convert the failure to PASS.
                    diagnose_sigsegv(args, log, exc, xvfb=True, setup=setup)
                    if stderr.is_file():
                        with stderr.open("rb") as stream:
                            stderr_text = stream.read(2_000_000).decode("utf-8", errors="replace")
                        case["process_generation"] = observed_process_generation(stderr_text)
                        if "[ProsperoEden] fatal startup failure: No completed Linux Vulkan frame" in stderr_text.splitlines():
                            lifecycle = lifecycle_receipt(result.read_text()) if result.is_file() else ""
                            exit_state = ("guest exited before frame" if "guest_exit_callback\tPASS" in lifecycle.splitlines()
                                          else "guest exit not established")
                            raise ValueError(
                                f"{title}: no completed Linux Vulkan frame; {exit_state}; "
                                f"KProcess={case['process_generation']}; expected {expected_generation}; "
                                f"runtime exit={exc.returncode}") from exc
                    raise
                finally:
                    if sustained:
                        for n in range(1, 4):
                            progress = work / f"host-progress-{n}.ppm"
                            if progress.is_file() and not progress.is_symlink() and progress.stat().st_size <= 3_000_000:
                                raw = progress.read_bytes()
                                name = f"{case['id']}-progress-{n}.ppm"
                                (out/name).write_bytes(raw)
                                case.setdefault("progress_artifacts", []).append({"file": name, "sha256": hashlib.sha256(raw).hexdigest()})
                    # Keep completed raw NS2 pixels even when the guest hangs
                    # after a Vulkan readback. This is diagnostic evidence,
                    # NEVER a qualified screenshot or a PASS receipt.
                    if expected_generation == "NS2":
                        image = work/"host-frame.ppm"
                        expected_header = b"P6\n1280 720\n255\n"
                        expected_bytes = len(expected_header) + 1280 * 720 * 3
                        try:
                            if (image.is_file() and not image.is_symlink() and
                                    image.stat().st_size == expected_bytes):
                                raw_pixels = image.read_bytes()
                                if raw_pixels.startswith(expected_header):
                                    name = f"{case['id']}-unverified-frame-{sample}.ppm"
                                    (out/name).write_bytes(raw_pixels)
                                    # The qualified screenshot retains its P6 header.
                                    # Do not shadow the outer 'pixels' buffer: the PASS
                                    # path writes that exact PPM after this finally block.
                                    diagnostic_rgb = raw_pixels[len(expected_header):]
                                    capture_history = ns2_unverified_capture_history(
                                        stderr.read_text(errors="replace") if stderr.is_file() else "")
                                    case.setdefault("unverified_frame_artifacts", []).append({
                                        "file": name,
                                        "sha256": hashlib.sha256(raw_pixels).hexdigest(),
                                        "nonuniform": diagnostic_rgb != diagnostic_rgb[:3] * (1280 * 720),
                                        "successful_readbacks": capture_history["successful_readbacks"],
                                        "late_rgb_readback_replaced_initial":
                                            capture_history["late_rgb_readback_replaced_initial"],
                                        "qualification": "UNVERIFIED; guest lifecycle not established",
                                    })
                        except OSError as error:
                            case.setdefault("diagnostic_capture_errors", []).append(str(error)[:250])
                    # Summarize the real streams BEFORE the per-stream artifact
                    # cap and TemporaryDirectory cleanup can discard evidence.
                    case["runtime_frontier"] = scan_runtime_streams(result, stderr, guest_log)
                    if expected_generation == "NS1":
                        try:
                            captured = capture_first_low_guest_callee(
                                guest_log, path, out, case["id"])
                            if captured is not None:
                                case["first_low_guest_callee"] = captured
                            # Distinguish kernel overwrite, a guest TLS write,
                            # and an already-corrupted slot at the first fault.
                            # Only the existing single-process log is read.
                            if guest_log.is_file():
                                with guest_log.open("rb") as stream:
                                    excerpt = stream.read(1024 * 1024).decode(
                                        "utf-8", errors="replace")
                                boundaries = (
                                    "EDEN_NS1_TLS_POLICY",
                                    "EDEN_NS1_TLS_GUEST_WRITE64",
                                    "EDEN_NS1_TLS_GUEST_WRITE32",
                                    "EDEN_NS1_TLS_SLOT_READ",
                                    "EDEN_NS1_TLS_FAULT_SLOT",
                                )
                                case["tls_slot_boundary"] = {
                                    key: [line.split(key, 1)[1].strip()[:300]
                                          for line in excerpt.splitlines() if key in line][:4]
                                    for key in boundaries
                                }
                        except (OSError, ValueError) as error:
                            case.setdefault("diagnostic_capture_errors", []).append(
                                "First low NRO code window: " + str(error)[:250])
                    if input_probe:
                        try:
                            mock_receipts = read_host_input_receipts(
                                stderr, b"EDEN_HOST_PAD_STIMULUS stage=mock_read")
                            guest_receipts = read_host_input_receipts(
                                guest_log, b"EDEN_HOST_GUEST_HID_EDGE buttons=")
                            case["host_pad_input_path"] = ns2_host_pad_stimulus_receipt(
                                mock_receipts, guest_receipts,
                                profile="menu-five" if input_probe == "menu-five" else
                                "menu-four" if input_probe == "menu-four" else
                                "menu-gameplay" if input_probe == "menu-gameplay" else
                                "gameplay" if input_probe in ("gameplay", "gameplay-late") else "confirm")
                        except (OSError, ValueError) as error:
                            case.setdefault("diagnostic_capture_errors", []).append(
                                "Host NPad input path: " + str(error)[:250])
                    if expected_generation == "NS2" and guest_log.is_file():
                        try:
                            with guest_log.open("rb") as stream:
                                first_window = stream.read(1_000_000)
                            cpu_fault = ns2_first_low_guest_read(first_window.decode("utf-8", errors="replace"))
                            if cpu_fault:
                                case.setdefault("first_guest_cpu_fault", []).append(cpu_fault)
                        except (OSError, ValueError) as error:
                            case.setdefault("diagnostic_capture_errors", []).append(
                                "First guest CPU fault: " + str(error)[:250])
                    if expected_generation == "NS2" and stderr.is_file():
                        try:
                            readbacks = ns2_gpu_image_boundary(stderr.read_text(errors="replace"))
                            if readbacks:
                                case.setdefault("gpu_source_readback", []).extend(readbacks)
                            coverage = ns2_gpu_draw_coverage(
                                stderr.read_text(errors="replace"))
                            if coverage:
                                case.setdefault("gpu_draw_coverage", []).extend(coverage)
                            tic_receipts = ns2_gpu_tic_resolution(
                                stderr.read_text(errors="replace"))
                            if tic_receipts:
                                case.setdefault("gpu_tic_resolution", []).extend(tic_receipts)
                        except (OSError, ValueError) as error:
                            case.setdefault("diagnostic_capture_errors", []).append(
                                "GPU source: " + str(error)[:250])
                    # NXEngine's own upstream logger writes to userdata
                    # alongside its NRO. Preserve the last completed producer
                    # stage, not just the host compositor's "LOADING" image.
                    cave_debug = work/"user/sdmc/switch/nxengine/userdata/debug.log"
                    if case["id"] == "ns2-cavestory":
                        try:
                            if cave_debug.is_file() and not cave_debug.is_symlink():
                                with cave_debug.open("rb") as source:
                                    raw = source.read(1024 * 1024 + 1)
                                case["guest_game_init_log"] = {
                                    "present": True,
                                    "complete_capture": len(raw) <= 1024 * 1024,
                                    "last_lines": raw[:1024 * 1024].decode(
                                        "utf-8", errors="replace").splitlines()[-24:],
                                }
                            else:
                                case["guest_game_init_log"] = {"present": False}
                        except OSError as error:
                            case.setdefault("diagnostic_capture_errors", []).append(
                                "NXEngine upstream log: " + str(error)[:250])
                    try:
                        trace["normal"] = archive_runtime_streams(trace_dir/"normal", {
                            "result.tsv": result, "stderr.log": stderr,
                            "nxengine-debug.log": cave_debug,
                            "nxlink-stdio.log": work/"nxlink-stdio.log",
                            "original-timeout-threads.txt": work/"original-timeout-threads.txt",
                            "original-timeout-backtrace.txt": work/"original-timeout-backtrace.txt",
                            "eden_log.txt": guest_log,
                            "eden_log.txt.old": guest_log.with_name("eden_log.txt.old"),
                            "xvfb-stdout.log": work/"xvfb-stdout.log",
                            "xvfb-stderr.log": work/"xvfb-stderr.log",
                        }, phase="ordinary-run")
                    except OSError as error:
                        trace["normal"] = {"phase": "ordinary-run", "error": str(error)[:500]}
                    with log.open("ab") as dst:
                        dst.write(f"\n--- capture {sample}/{samples} ---\n".encode())
                        for p in (result, stderr, guest_log, work/"nxlink-stdio.log",
                                  work/"xvfb-stdout.log", work/"xvfb-stderr.log",
                                  work/"timeout-gdb.log"):
                            if p.is_file():
                                dst.write(("\n--- " + p.name + " ---\n").encode())
                                dst.write(bounded_capture(p))
            if (provenance(engine) != data["source_pair"] or digest(binary) != data["binary_sha256"]
                    or digest(path) != before):
                raise ValueError("source pair, runtime or input changed during Vulkan frame test")
            hashes.append(hashlib.sha256(pixels).hexdigest())
            name = case["id"] + (".ppm" if sample == 1 else f"-{sample}.ppm")
            (out/name).write_bytes(pixels)
        if capture_after_pad:
            evidence = case.get("host_pad_input_path", {})
            menu_gameplay = input_probe == "menu-gameplay"
            menu_four = input_probe == "menu-four"
            menu_five = input_probe == "menu-five"
            expected_steps = ([1, 2, 3, 4, 5] if menu_five else
                              [1, 2, 3, 4] if (menu_gameplay or menu_four) else
                              [1, 2, 3])
            if evidence.get("mock_read_steps") != expected_steps:
                raise ValueError("Paired post-input capture lacks complete native PadRead sequence")
            published_edges = [int(edge["rising"], 16) for edge in evidence.get("guest_hid_edges", [])
                               if edge["first_applet_written"]]
            published = set(published_edges)
            if menu_five:
                if published_edges != [0x1] * 5:
                    raise ValueError("Five-confirmation capture lacks five distinct guest A edges")
                required = {0x1}
                description = "Host PadRead A/A/A/A/A and five guest NPad edges"
            elif menu_four:
                # Four separate guest-confirmed presses, not four callbacks
                # observing the same held A or just one successful key.
                if published_edges != [0x1, 0x1, 0x1, 0x1]:
                    raise ValueError("Four-confirmation capture lacks distinct guest A edges")
                required = {0x1}
                description = "Host PadRead A/A/A/A and four guest NPad edges"
            elif menu_gameplay:
                # A set alone cannot distinguish one A from three separate
                # confirmations. Require all four original rising edges.
                if published_edges != [0x1, 0x1, 0x1, 0x2000]:
                    raise ValueError("Menu gameplay capture lacks three distinct guest A edges followed by Up")
                required = {0x1, 0x2000}
                description = "Host PadRead A/A/A/Up and all four guest NPad edges"
            elif input_probe in ("gameplay", "gameplay-late"):
                required = {0x1, 0x2000, 0x4000}
                description = "Host PadRead A/Up/Right and guest NPad A/Up/Right"
            else:
                required = {0x400, 0x1}
                description = "Host PadRead Plus/A/A and guest NPad Plus/A"
            if not required.issubset(published):
                raise ValueError("Paired post-input capture lacks expected controls in guest NPad shared memory")
            case["paired_input_boundary"] = (
                description + " written BEFORE screenshot; "
                "guest input consumption and gameplay not yet established")
        limitation = ("; no gameplay or PS5 proof" if expected_generation == "NS2"
                      else "; no gameplay, NS2 or PS5 proof")
        observed = ("three distinct post-input RGB frames over >=10s and >=30 compositor callbacks"
                    if sustained else f"{samples}/{samples} independent non-uniform Vulkan screenshots")
        case.update(status="PASS", reason=f"{title} {expected_generation}: {observed} on Mesa software device, clean lifecycles; frame SHA-256="+", ".join(hashes)+limitation,
                    seconds=round(time.monotonic()-started, 2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        case.update(status="TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "FAIL",
                    reason=str(exc)[:500], seconds=round(time.monotonic()-started, 2))


def observe_game(engine, out, data, game, path, case):
    started = time.monotonic()
    log = out / (case["id"] + ".log")
    binary = engine / "build/headless-host/eden-headless"
    try:
        if provenance(engine) != data["source_pair"] or digest(binary) != data["binary_sha256"]:
            raise ValueError("source pair or runtime changed before game observation")
        before = digest(path)
        case["input_sha256"] = before
        with tempfile.TemporaryDirectory(prefix="encore-corpus-run-") as tmp:
            work = Path(tmp)
            (work / "user").mkdir()
            result, stderr = work / "result.tsv", work / "stderr.log"
            guest_log = work / "user/log/eden_log.txt"
            outcome = "exit"
            try:
                # The existing host --game path has a 600-second observation
                # window; cap CI independently without changing runtime owners.
                run_logged([str(binary), str(path), "--game"], work, result, stderr, 60)
            except subprocess.TimeoutExpired:
                outcome = "deadline"
            except subprocess.CalledProcessError:
                outcome = "error"
            case["runtime_frontier"] = scan_runtime_streams(result, stderr, guest_log)
            # Do not let a retained log excerpt change lifecycle validation.
            # The small receipt streams remain complete; only the guest log is bounded.
            texts = [p.read_text(errors="replace") if p.is_file() else "" for p in (result, stderr)]
            texts.append(bounded_capture(guest_log).decode("utf-8", errors="replace"))
            with log.open("w", encoding="utf-8") as dst:
                dst.write("NRO SHA-256: " + before + "\nOutcome: " + outcome + "\n")
                for p, content in zip((result, stderr, guest_log), texts):
                    dst.write("\n--- " + p.name + " ---\n" + content + "\n")
            case["process_generation"] = observed_process_generation(texts[1])
            status, reason = classify_game_observation(
                *texts, outcome, expected_generation=game["generation"])
            if case["runtime_frontier"].get("first_critical"):
                status, reason = "FAIL", "Explicit Critical in complete emitted guest log; see runtime frontier"
        if (provenance(engine) != data["source_pair"] or digest(binary) != data["binary_sha256"]
                or digest(path) != before):
            raise ValueError("source pair, runtime or game changed during observation")
        case.update(status=status, reason=reason, seconds=round(time.monotonic()-started, 2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        case.update(status="FAIL", reason=str(exc)[:500],
                    seconds=round(time.monotonic()-started, 2))
