# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT
"""Applies the playbooks in a test container and checks the result.

Every playbook is applied twice: the second run must report no changes, which
is the idempotence contract. The assertions about the resulting system live in
assertions.py.
"""

import re
import shutil
import subprocess

import distro

import assertions
from assertions import assert_equals, assert_true


def run_group(fn, name, *args):
    print(f"::group::{name}")
    fn(*args)
    print("::endgroup::")


def executable(name):
    """Locate a tool, falling back to where pip installs it for the test user."""
    return shutil.which(name) or f"/home/user/.local/bin/{name}"


def install_ansible_galaxy_dependencies():
    subprocess.run([executable("ansible-galaxy"), "install", "-r", "requirements.yml"],
                   check=True)


def run_ansible(playbook):
    command = [
        executable("ansible-playbook"),
        # ansible.cfg points at the inventory for a real machine, which has no
        # credentials to escalate with. The escalation method itself comes from
        # ANSIBLE_BECOME_METHOD, which each Containerfile sets.
        "--inventory",
        "test/container/inventory.yml",
        "--skip-tags",
        "notest",
    ]
    assert_equals(
        subprocess.run(command + ["-vv", playbook]).returncode,
        0,
        f"Expected running playbook '{playbook}' to return exit code 0.",
    )
    # Idempotence check: Run again and verify nothing fails or changes the second time
    # Idea via https://github.com/geerlingguy/mac-dev-playbook/blob/7382e0241fe27cf17fabe31582af0269551e7004/.github/workflows/ci.yml#L71
    rerun = subprocess.run(command + [playbook], capture_output=True)

    rerun_stdout = rerun.stdout.decode("utf-8")
    rerun_stderr = rerun.stderr.decode("utf-8")
    assert_equals(
        rerun.returncode,
        0,
        f"Expected running playbook '{playbook}' (second run) to return exit code 0.\n{rerun_stdout}\n{rerun_stderr}",
    )
    # The recap has one line per host; every counter on every line has to be 0
    recap = re.findall(r"\b(changed|failed|unreachable)=(\d+)", rerun_stdout)
    assert_true(
        recap and all(count == "0" for _, count in recap),
        f"Idempotence check failed: expected changed=0, failed=0 and unreachable=0 in the recap:\n{rerun_stdout}",
    )


def print_ansible_version():
    subprocess.run([executable("ansible-playbook"), "--version"])


def print_os_version():
    print(distro.name(pretty=True))


def print_sbom():
    if distro.id() == 'debian' or distro.id() == 'ubuntu':
        subprocess.run(['dpkg-query', '--list', '--no-pager'])

    if distro.id() == 'centos' or distro.id() == 'fedora' or distro.id() == 'almalinux' or distro.id() == 'rocky':
        subprocess.run(['dnf', '--assumeyes', 'list', 'installed'])

    if 'opensuse' in distro.id():
        subprocess.run(['zypper', 'search', '--installed-only', '--details'])


def main():
    print_ansible_version()
    print_os_version()

    run_group(install_ansible_galaxy_dependencies, "Install Dependencies from Ansible Galaxy")
    run_group(run_ansible, "Running Playbook common", "playbooks/common.yml")
    run_group(run_ansible, "Running Playbook desktop", "playbooks/desktop.yml")
    run_group(print_sbom, "Print SBOM")

    run_group(assertions.assert_system_properties,
              "Assert Properties of Installed System")
    run_group(assertions.assert_system_locale, "Assert System Locale")
    run_group(assertions.assert_rust_toolchain, "Assert Rust Toolchain")
    run_group(assertions.assert_upstream_dev_tools,
              "Assert Upstream Development Tools")
    run_group(assertions.assert_uv_installed, "Assert Uv Installed")
    run_group(assertions.assert_telemetry_opt_out, "Assert Telemetry Opt-Out")
    run_group(assertions.assert_spellcheck_locales, "Assert Spellcheck Locales")
    run_group(assertions.assert_firefox_setup, "Assert Firefox Setup")
    run_group(assertions.assert_tor_browser_setup, "Assert Tor Browser Setup")
    run_group(assertions.assert_grind_installed, "Assert grind Installed")
    run_group(assertions.assert_grind_dev_setup, "Assert grind Development Setup")
    run_group(assertions.assert_windows_vm_setup, "Assert windows-vm Setup")
    run_group(assertions.assert_libreoffice_locale,
              "Assert LibreOffice Locale")
    run_group(assertions.assert_addon_ids_match_their_xpi,
              "Assert Firefox Add-on IDs")


if __name__ == "__main__":
    main()
