#!/usr/bin/env python3

# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT

"""Throwaway Windows VMs.

    windows-vm install Win11.iso     once per Windows: it installs itself as a "base"
    windows-vm start                 a clean Windows, gone when it is shut down
    windows-vm new NAME              one that stays until: windows-vm delete NAME
    windows-vm start NAME            that one again
    windows-vm status                what there is, and the disk space it takes

A base is never changed; VMs write to a small copy on top of it. They run in the user's own
libvirt session, without root. Everything is in ~/.local/share/windows-vm.
"""

import argparse
import contextlib
import fcntl
import json
import mmap
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path
from xml.sax.saxutils import quoteattr

GUEST = Path(__file__).resolve().parent / "guest"
STATE = Path(os.environ.get("WINDOWS_VM_HOME")
             or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "windows-vm")
BASES, VMS, CACHE = STATE / "bases", STATE / "vms", STATE / "cache"

FIREFOX = "https://download.mozilla.org/?product=firefox-latest-ssl&os=win64&lang=en-US"
# Display driver and SPICE agent, for the clipboard and the screen size
TOOLS_VERSION = "0.1.302-1"
TOOLS = ("https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/archive-virtio/"
         f"virtio-win-{TOOLS_VERSION}/virtio-win-guest-tools.exe")
TOOLS_SHA256 = "d8ae9ea1e943384ac195e012cd36f82c3161620e5fc9529be4e42e6f420e222d"

DISK_SIZE = "64G"  # what Windows 11 asks for; the file only grows to what is used
FREE_TO_INSTALL, FREE_TO_START = 40, 10  # GiB
MEMORY = {"10": 4, "11": 6}  # GiB
NETWORKS = ("offline", "internet", "lan")
ESCAPES = re.compile(r"\x1b\[[0-9;=?]*[A-Za-z]")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")

FIREFOX_POLICIES = {"policies": {
    "DisableTelemetry": True,
    "DisableFirefoxStudies": True,
    "DontCheckDefaultBrowser": True,
    "NoDefaultBookmarks": True,
    "OverrideFirstRunPage": "",
    "OverridePostUpdatePage": "",
    "SkipTermsOfUse": True,
    "FirefoxHome": {"SponsoredTopSites": False, "SponsoredStories": False, "Stories": False},
    "UserMessaging": {"ExtensionRecommendations": False, "FeatureRecommendations": False,
                      "MoreFromMozilla": False, "SkipOnboarding": True},
}}


class Problem(Exception):
    """Something to tell the user, without a traceback."""


def run(*command, **options):
    try:
        return subprocess.run([str(part) for part in command], check=True, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options).stdout
    except FileNotFoundError:
        raise Problem(f"{command[0]} is not installed") from None
    except subprocess.CalledProcessError as error:
        raise Problem(f"{command[0]}: {error.stderr.strip() or error.stdout.strip()}") from None


def virsh(*command):
    return run("virsh", "--quiet", "--connect", "qemu:///session", *command)


def domain(name):
    return f"windows-vm-{name}"


def running():
    prefix = domain("")
    return {line[len(prefix):] for line in virsh("list", "--name").split() if line.startswith(prefix)}


def forget(name):
    """GNOME Boxes keeps the machines it has shown, with nothing behind them."""
    if domain(name) in virsh("list", "--all", "--name").split() and name not in running():
        virsh("undefine", domain(name), "--nvram", "--tpm")


def need_space(gib):
    STATE.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(STATE).free / 2**30
    if free < gib:
        raise Problem(f"only {free:.0f} GiB free in {STATE}, and this wants {gib}")


def used(path):
    """What a file or folder takes on disk, in GiB: the images are sparse."""
    files = [path] if path.is_file() else path.rglob("*")
    return sum(file.lstat().st_blocks * 512 for file in files) / 2**30


@contextlib.contextmanager
def locked(name):
    """Held for as long as a windows-vm looks after this VM. Yields whether that is this one."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f".{name}.lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            Path(lock.name).unlink(missing_ok=True)


# --- The machine ---------------------------------------------------------------------------

def cdrom(path, target):
    return (f"<disk type='file' device='cdrom'><driver name='qemu' type='raw'/>"
            f"<source file={quoteattr(str(path))}/><target dev='{target}' bus='sata'/><readonly/></disk>")


def machine(name, folder, *, memory, keep, clipboard=False, devices="", qemu=""):
    """Only hardware Windows has drivers for, plus a display the guest tools have one for.
    Secure Boot and the TPM are what Windows 11 insists on, and 10 does not mind them."""
    yes = "yes" if clipboard else "no"
    return f"""
<domain type='kvm' xmlns:qemu='http://libvirt.org/schemas/domain/qemu/1.0'>
  <name>{domain(name)}</name>
  <uuid>{uuid.uuid5(uuid.NAMESPACE_URL, str(folder))}</uuid>
  <title>Windows: {name}</title>
  <memory unit='GiB'>{memory}</memory>
  <vcpu>{min(4, os.cpu_count() or 1)}</vcpu>
  <os firmware='efi'>
    <type arch='x86_64' machine='q35'>hvm</type>
    <firmware><feature enabled='yes' name='secure-boot'/><feature enabled='yes' name='enrolled-keys'/></firmware>
    <boot dev='hd'/><boot dev='cdrom'/>
  </os>
  <features>
    <acpi/><apic/><smm state='on'/>
    <hyperv><relaxed state='on'/><vapic state='on'/><spinlocks state='on' retries='8191'/>
      <vpindex state='on'/><runtime state='on'/><synic state='on'/><stimer state='on'/></hyperv>
  </features>
  <cpu mode='host-passthrough'><topology sockets='1' cores='{min(4, os.cpu_count() or 1)}' threads='1'/></cpu>
  <clock offset='localtime'><timer name='hypervclock' present='yes'/><timer name='hpet' present='no'/></clock>
  <on_poweroff>destroy</on_poweroff><on_reboot>restart</on_reboot><on_crash>destroy</on_crash>
  <devices>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2' cache='{'writeback' if keep else 'unsafe'}' discard='unmap'/>
      <source file={quoteattr(str(folder / 'disk.qcow2'))}/><target dev='sda' bus='sata'/></disk>
    {devices}
    <tpm model='tpm-crb'><backend type='emulator' version='2.0'/></tpm>
    <controller type='usb' model='qemu-xhci'/>
    <input type='tablet' bus='usb'/>
    <serial type='file'><source path={quoteattr(str(folder / 'said.txt'))}/><target port='0'/></serial>
    <channel type='spicevmc'><target type='virtio' name='com.redhat.spice.0'/></channel>
    <graphics type='spice'><listen type='none'/>
      <clipboard copypaste='{yes}'/><filetransfer enable='no'/></graphics>
    <sound model='ich9'/><audio id='1' type='spice'/>
    <video><model type='qxl' ram='65536' vram='65536' vgamem='65536'/></video>
  </devices>
  {qemu}
</domain>"""


def boot(name, folder, **options):
    (folder / "said.txt").write_text("")
    description = folder / "machine.xml"
    description.write_text(machine(name, folder, **options))
    forget(name)
    virsh("create", description)


def internet(folder):
    """The internet without the LAN and the host, and without root: passt carries the VM's
    traffic into a network namespace of its own, which only pasta and firewall.nft lead out of."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or folder)
    socket = runtime / f"windows-vm-{uuid.uuid4().hex[:8]}"
    dns = "192.0.2.53"
    # Not as the namespace's root: SELinux keeps passt from giving that up, and like this it has no
    # say over the firewall either.
    passt = ["unshare", "--user", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}",
             "passt", "--foreground", "--one-off", "--quiet", "--ipv4-only", "--socket", str(socket),
             "--address", "10.0.2.15", "--netmask", "24", "--gateway", "10.0.2.2", "--dns", dns,
             "--no-map-gw", "--tcp-ports", "none", "--udp-ports", "none"]
    command = ["pasta", "--config-net", "--quiet", "--ipv4-only", "--no-map-gw", "--dns-forward", dns,
               "--tcp-ports", "none", "--udp-ports", "none", "--tcp-ns", "none", "--udp-ns", "none",
               "--", "sh", "-c", 'nft -f "$0" && exec "$@"', str(GUEST / "firewall.nft"), *passt]
    log = folder / "network.txt"
    with open(log, "w", encoding="utf-8") as output:
        # In a session of its own, so that Ctrl+C here does not take the VM's network away
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                   start_new_session=True)
    for _ in range(100):
        if socket.exists():
            time.sleep(0.3)  # passt isolates itself only now, which can still fail
            if process.poll() is None:
                break
        if process.poll() is not None:
            raise Problem(f"no network: {log.read_text().strip()}")
        time.sleep(0.1)
    else:
        process.terminate()
        raise Problem(f"no network after 10 seconds: {log.read_text().strip()}")
    return (f"<qemu:commandline><qemu:arg value='-netdev'/>"
            f"<qemu:arg value='stream,id=windowsvm,server=off,addr.type=unix,addr.path={socket}'/>"
            f"<qemu:arg value='-device'/>"
            f"<qemu:arg value='e1000e,netdev=windowsvm,mac=52:54:00:77:69:6e,bus=pcie.0,addr=0x10'/>"
            f"</qemu:commandline>"), process, str(socket)


def show(name):
    """A window on the VM. Closing it does not stop the VM."""
    if shutil.which("virt-viewer"):
        command = ["virt-viewer", "--connect", "qemu:///session", "--attach", domain(name)]
    elif shutil.which("gnome-boxes"):
        command = ["gnome-boxes", "--open-uuid", virsh("domuuid", domain(name)).strip()]
    else:
        raise Problem("neither virt-viewer nor gnome-boxes is installed")
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def make_cd(target, folder):
    run("xorriso", "-as", "mkisofs", "-quiet", "-iso-level", "4", "-J", "-joliet-long", "-r",
        "-V", "WINDOWS_VM", "-o", target, folder)


def follow(name, folder, minutes=None):
    """Wait for the VM to stop, printing what its scripts say. Returns all of that."""
    end = time.monotonic() + minutes * 60 if minutes else None
    said, shown = folder / "said.txt", 0
    while True:
        alive = name in running()
        lines = said.read_bytes().decode("utf-8", "replace").replace("\r", "").split("\n")
        for line in lines[shown:-1]:
            # It comes from the guest: nothing in it may reach the terminal's controls.
            line = "".join(c if c.isprintable() else "?" for c in ESCAPES.sub("", line))
            if line and "BdsDxe:" not in line:  # the firmware's own messages
                print(f"  {line}", flush=True)
        shown = len(lines) - 1
        if not alive:
            return lines
        failed = minutes and any(line.startswith("failed:") for line in lines)
        if failed or (end and time.monotonic() > end):
            with contextlib.suppress(Problem):
                virsh("screenshot", domain(name), STATE / "stuck.png")
            virsh("destroy", domain(name))
            why = "the installation failed" if failed else f"not finished after {minutes} minutes"
            raise Problem(f"{why}; the last screen is in {STATE / 'stuck.png'}")
        time.sleep(1)


# --- Installing ----------------------------------------------------------------------------

def look_into(iso):
    """Windows' language and its editions, from the volume label and the image's own index."""
    with open(iso, "rb") as file:
        file.seek(0x8000 + 40)
        label = re.match(rb"\w+_X64\w*_([A-Z]{2,3})-([A-Z]{2})_", file.read(32))
        if not label:
            raise Problem(f"{iso} is not a Windows installation ISO for x64 from Microsoft")
        language = f"{label[1].decode().lower()}-{label[2].decode()}"
        start, end, editions = "<NAME>Windows 1".encode("utf-16le"), "</NAME>".encode("utf-16le"), set()
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            last = data.rfind(start)
            at = data.find(start, max(0, last - 2**20)) if last >= 0 else -1
            while at >= 0:
                stop = data.find(end, at, at + 400)
                if stop >= 0:
                    editions.add(data[at + len("<NAME>") * 2:stop].decode("utf-16le"))
                at = data.find(start, at + 2)
    return language, editions


def download(url, name, sha256=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    target, part = CACHE / name, CACHE / f"{name}.part"
    if sha256 is None or not target.exists():
        print(f"downloading {name}", flush=True)
        with urllib.request.urlopen(url, timeout=60) as response, open(part, "wb") as file:
            shutil.copyfileobj(response, file)
        part.replace(target)
    if sha256 and run("sha256sum", target).split()[0] != sha256:
        target.unlink()
        raise Problem(f"{name} is not the file it should be")
    return target


def accept_licence(edition):
    print(f"An unattended installation accepts Microsoft's licence terms for {edition} in your name:\n"
          "https://www.microsoft.com/useterms\n"
          "It is installed without a product key and never activated, which is not a licence.")
    try:
        answer = input("Do you accept the terms? Type yes: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        raise Problem("not installed")


def press_any_key(name):
    """The CD starts only if a key is pressed, for as long as it asks."""
    for _ in range(60):
        statistics = virsh("domblkstat", domain(name), "sdb").split()
        if int(statistics[statistics.index("rd_bytes") + 1]) > 30 * 2**20:
            return
        virsh("send-key", domain(name), "KEY_SPACE")
        time.sleep(0.5)
    virsh("destroy", domain(name))
    raise Problem("the ISO did not start")


def install(options):
    begun = time.monotonic()
    iso = options.iso.resolve()
    if not iso.is_file() or not iso.stat().st_size:
        raise Problem(f"no ISO at {iso}, or it is still being downloaded")
    language, editions = look_into(iso)
    edition = next((name for name in editions
                    if re.fullmatch(rf"Windows 1[01] {re.escape(options.edition)}", name)), None)
    if not edition:
        raise Problem(f"no {options.edition} in there, only: {', '.join(sorted(editions)) or 'nothing'}")
    version = edition.split()[1]
    need_space(FREE_TO_INSTALL)
    accept_licence(edition)

    base = f"{version}-{options.edition.lower().replace(' ', '-')}-{time.strftime('%Y%m%d-%H%M')}"
    firefox = download(FIREFOX, "firefox.exe")
    tools = download(TOOLS, f"guest-tools-{TOOLS_VERSION}.exe", TOOLS_SHA256)
    zone = os.path.realpath("/etc/localtime").partition("/zoneinfo/")[2] or "Etc/UTC"

    with locked("install") as mine, tempfile.TemporaryDirectory(dir=STATE, prefix=".install-") as scratch:
        if not mine:
            raise Problem("an installation is running already")
        folder = Path(scratch)
        content = folder / "cd"
        content.mkdir()
        answers = (GUEST / "autounattend.xml").read_text()
        for key, value in {"LANGUAGE": language, "KEYBOARD": options.keyboard, "IMAGE": edition}.items():
            answers = answers.replace(f"@{key}@", value)
        (content / "autounattend.xml").write_text(answers)
        (content / "timezone.txt").write_text(zone)
        (content / "policies.json").write_text(json.dumps(FIREFOX_POLICIES, indent=2))
        for name in ("system.ps1", "user.ps1", "taskbar.xml"):
            shutil.copy(GUEST / name, content)
        shutil.copy(firefox, content / "firefox.exe")
        shutil.copy(tools, content / "guest-tools.exe")
        make_cd(folder / "answers.iso", content)
        run("qemu-img", "create", "-f", "qcow2", folder / "disk.qcow2", DISK_SIZE)

        name = f"install-{version}"
        try:
            # No network: nothing to update from, sign in to or activate with
            boot(name, folder, memory=MEMORY[version], keep=False,
                 devices=cdrom(iso, "sdb") + cdrom(folder / "answers.iso", "sdc"))
            press_any_key(name)
            print(f"{edition} ({language}) installs itself; nothing needs clicking", flush=True)
            if options.show:
                show(name)
            if "finished" not in follow(name, folder, minutes=90):
                raise Problem("Windows stopped before it was done")
        finally:
            if name in running():
                virsh("destroy", domain(name))
            forget(name)
        BASES.mkdir(exist_ok=True)
        target = BASES / f"{base}.qcow2"
        (folder / "disk.qcow2").rename(target)
        target.chmod(0o444)
    print(f"{base} is ready after {(time.monotonic() - begun) / 60:.0f} minutes, {used(target):.1f} GiB. "
          f"The ISO is not needed any more.")


# --- Virtual machines ----------------------------------------------------------------------

def bases():
    """The one to use first: the highest Windows, and of that the newest."""
    return sorted(BASES.glob("*.qcow2"), reverse=True,
                  key=lambda path: (path.stem.split("-")[0], path.stat().st_mtime))


def find_base(wanted):
    for path in bases():
        if wanted in (None, path.stem) or path.stem.startswith(f"{wanted}-"):
            return path
    raise Problem(f"no base{f' for {wanted}' if wanted else ''} yet: windows-vm install WINDOWS.iso")


def settings(name):
    try:
        return json.loads((VMS / name / "vm.json").read_text())
    except FileNotFoundError:
        raise Problem(f"there is no VM called {name}") from None


def collect(name):
    """After the VM stopped: its output folder to the host, and a throwaway VM away."""
    folder, vm = VMS / name, settings(name)
    forget(name)
    if "socket" in vm:
        Path(vm.pop("socket")).unlink(missing_ok=True)
    image = folder / "out.img"
    if image.exists():
        target = Path(vm["out"])
        target.mkdir(parents=True, exist_ok=True)
        listing = run("mdir", "-i", image, "-b", "-a", "::")
        entries = [line for line in listing.splitlines()
                   if line.strip() and "System Volume Information" not in line and "$RECYCLE.BIN" not in line]
        if entries:
            run("mcopy", "-i", image, "-s", "-n", "-o", *entries, f"{target}/")
        image.unlink()
        print(f"{len(entries)} entries from {name} are in {target}")
    if not vm["keep"]:
        shutil.rmtree(folder)


def tidy():
    """Look after the VMs that stopped while no windows-vm was waiting for them."""
    for folder in VMS.glob("*/vm.json"):
        name = folder.parent.name
        with locked(name) as mine:
            if mine and name not in running():
                try:
                    collect(name)
                except Problem as problem:
                    print(f"windows-vm: {name}: {problem}", file=sys.stderr)


def create(name, options, keep):
    base = find_base(options.windows)
    folder = VMS / name
    folder.mkdir(parents=True)
    run("qemu-img", "create", "-f", "qcow2", "-b", base, "-F", "qcow2", folder / "disk.qcow2")
    (folder / "vm.json").write_text(json.dumps({
        "base": base.stem, "keep": keep, "network": options.net or "offline",
        "clipboard": bool(options.clipboard), "memory": options.memory or MEMORY[base.stem.split("-")[0]],
    }))


def start(options):
    name = options.name
    # Everything that can be wrong with the request, before anything is made
    if options.given and not options.given.is_dir():
        raise Problem(f"{options.given} is not a folder")
    if options.out and options.out.exists() and (not options.out.is_dir() or any(options.out.iterdir())):
        raise Problem(f"{options.out} is not an empty folder; files of the host are never overwritten")
    need_space(FREE_TO_START)
    if options.command == "new":
        if not NAME.fullmatch(name) or name.startswith("install-"):
            raise Problem("a name is made of a-z, 0-9 and -, and does not start with install-")
        if (VMS / name).exists():
            raise Problem(f"there is a {name} already: windows-vm start {name}")
        create(name, options, keep=True)
    elif name is None:
        name = f"throwaway-{uuid.uuid4().hex[:6]}"
        create(name, options, keep=False)
    elif options.windows:
        raise Problem(f"{name} has its Windows already")

    with locked(name) as mine:
        vm = settings(name)
        if not mine or name in running():
            raise Problem(f"{name} is running already: windows-vm show {name}")
        for key, value in {"network": options.net, "clipboard": options.clipboard,
                           "memory": options.memory}.items():
            if value is not None:
                vm[key] = value
        folder = VMS / name
        network = None
        try:
            devices, qemu = hand_over(folder, vm, options), ""
            (folder / "vm.json").write_text(json.dumps(vm))
            if vm["network"] == "lan":
                devices += "<interface type='user'><model type='e1000e'/></interface>"
            elif vm["network"] == "internet":
                qemu, network, vm["socket"] = internet(folder)
                (folder / "vm.json").write_text(json.dumps(vm))
            boot(name, folder, memory=vm["memory"], keep=vm["keep"], clipboard=vm["clipboard"],
                 devices=devices, qemu=qemu)
        except BaseException:
            if network:
                network.terminate()
            if not vm["keep"]:
                shutil.rmtree(folder)
            raise
        print(f"{name} is starting: {vm['base']}, network: {vm['network']}, "
              f"clipboard: {'shared' if vm['clipboard'] else 'separate'}", flush=True)
        if options.show:
            show(name)
        try:
            follow(name, folder)
        except KeyboardInterrupt:
            print(f"\n{name} goes on without this command. Shut Windows down, or: windows-vm stop {name}")
            return
        collect(name)


def hand_over(folder, vm, options):
    """The CD with what goes into the VM, and the disk for what comes out."""
    devices = ""
    if options.given or options.out:
        content = folder / "cd"
        shutil.rmtree(content, ignore_errors=True)
        content.mkdir()
        shutil.copy(GUEST / "logon.ps1", content)
        if options.given:
            shutil.copytree(options.given, content / "in")
        make_cd(folder / "in.iso", content)
        shutil.rmtree(content)
        devices += cdrom(folder / "in.iso", "sdb")
    if options.out:
        vm["out"] = str(options.out.resolve())
        image = folder / "out.img"
        with open(image, "wb") as file:
            file.truncate(8 * 2**30)  # sparse
        run("mkfs.vfat", "-F", "32", "-n", "OUT", image)
        devices += (f"<disk type='file' device='disk'><driver name='qemu' type='raw'/>"
                    f"<source file={quoteattr(str(image))}/>"
                    f"<target dev='sdd' bus='usb' removable='on'/></disk>")
    return devices


def stop(options):
    settings(options.name)
    if options.name in running():
        virsh("destroy", domain(options.name))


def delete(options):
    vm = settings(options.name)
    with locked(options.name) as mine:
        if not mine or options.name in running():
            raise Problem(f"{options.name} is running; shut it down, or: windows-vm stop {options.name}")
        if vm["keep"]:
            forget(options.name)
            shutil.rmtree(VMS / options.name)


def delete_base(options):
    path = BASES / f"{options.base}.qcow2"
    if not path.exists():
        raise Problem(f"there is no base called {options.base}")
    users = [folder.parent.name for folder in VMS.glob("*/vm.json")
             if settings(folder.parent.name)["base"] == options.base]
    if users:
        raise Problem(f"{options.base} is still used by {', '.join(users)}")
    path.unlink()


def status(_):
    active = running()
    for path in bases():
        print(f"base  {path.stem:32} {used(path):6.1f} GiB")
    for file in sorted(VMS.glob("*/vm.json")):
        name, vm = file.parent.name, settings(file.parent.name)
        print(f"vm    {name:32} {used(file.parent):6.1f} GiB  {'running' if name in active else 'stopped'}, "
              f"on {vm['base']}, network: {vm['network']}")
    if STATE.exists():
        print(f"{used(STATE):.1f} GiB in {STATE}, {shutil.disk_usage(STATE).free / 2**30:.0f} GiB free")


def main():
    parser = argparse.ArgumentParser(prog="windows-vm", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name, action, text):
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(action=action)
        return sub

    sub = command("install", install, "install Windows from an ISO, as a base for VMs")
    sub.add_argument("iso", type=Path)
    sub.add_argument("--edition", default="Education",
                     help="default: Education, which honours the policies that Pro ignores")
    sub.add_argument("--keyboard", default="0409:00000409", metavar="LAYOUT",
                     help="as Windows numbers or names it, such as de-DE; default: US")
    sub.add_argument("--no-show", dest="show", action="store_false", help="do not open a window")

    for name, text in (("start", "start a clean throwaway Windows, or the named VM"),
                       ("new", "make a VM that stays, and start it")):
        sub = command(name, start, text)
        sub.add_argument("name", **({"nargs": "?"} if name == "start" else {}))
        sub.add_argument("--windows", metavar="10|11|BASE", help="default: the newest Windows there is a base of")
        sub.add_argument("--net", choices=NETWORKS,
                         help="offline (default); internet, without the LAN and the host; "
                              "or lan, which reaches those as well")
        sub.add_argument("--in", dest="given", type=Path, metavar="FOLDER",
                         help="copied to the desktop; a logon.ps1 in it is run")
        sub.add_argument("--out", type=Path, metavar="FOLDER",
                         help="gets what is on the VM's OUT drive once it is shut down")
        sub.add_argument("--clipboard", action=argparse.BooleanOptionalAction,
                         help="share the clipboard; Windows can then read all that is copied here")
        sub.add_argument("--memory", type=int, metavar="GIB")
        sub.add_argument("--no-show", dest="show", action="store_false", help="do not open a window")

    command("show", lambda options: show(options.name), "open a window on a running VM").add_argument("name")
    command("stop", stop, "switch a VM off without asking Windows").add_argument("name")
    command("delete", delete, "delete a VM and its disk").add_argument("name")
    command("delete-base", delete_base, "delete a base no VM uses").add_argument("base")
    command("status", status, "list bases and VMs, and the disk space they take")

    options = parser.parse_args()
    os.environ["PATH"] += ":/usr/sbin:/sbin"  # mkfs.vfat and nft, which Debian keeps from users
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        tidy()
        options.action(options)
    except Problem as problem:
        sys.exit(f"windows-vm: {problem}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
