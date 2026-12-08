"""Resolve a verified OpenKit base and its APP/filesystem layout."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
CATALOG = HERE / "base_packages.json"
DEFAULT = "openkit"
CANDIDATE = "f6d-d-20261207"
IMAGES = (("bl", "ap_bootloader.bin"), ("ap img", "ap_lierda_app.bin"),
          ("cp img", "cp-demo-flash.bin"))
CODE_ADJUST = {"lite": 0, "pro": 0x4B000, "hm-pro": 0}
FLASH_XIP_OFFSET = 0x800000
FLASH_SECTOR = 0x1000
MIN_FILESYSTEM = 2 * FLASH_SECTOR
HM_MAP_HASHES = {
    "partition_info.txt": "3a65f386d12f107e6c30c28acc6207f8842c890f3a8a925ce7f8b01a10c642f0",
    "mem_map.txt": "098675a52c94d288b9eb1f649bc1af2c830a7d8f3f683f7b133620ced226d2c9",
}
LIBRARIES = {
    "ELF": "ap_lierda_app.elf", "AUDIO": "lib/libliot_audio2.a",
    "MQTT": "lib/libliot_mqtts.a", "API": "lib/lib_baseapi.a",
    "NV": "lib/libliot_nv.a",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def approved(profile_id: str) -> dict:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    if profile_id not in catalog:
        raise ValueError(f"Unknown F6D_D profile: {profile_id}")
    return catalog[profile_id]


def verify_files(base: Path, expected: dict[str, str]) -> None:
    if not base.is_dir() or base.resolve() != base:
        raise ValueError(f"Missing or redirected F6D_D directory: {base}")
    files = {}
    for path in base.rglob("*"):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"Unexpected link in F6D_D: {path}")
        if path.is_file():
            files[path.relative_to(base).as_posix()] = path
    if files.keys() != expected.keys():
        raise ValueError(f"Unexpected F6D_D files, missing {sorted(expected.keys() - files.keys())}, "
                         f"extra {sorted(files.keys() - expected.keys())}")
    for name, path in files.items():
        if sha256(path) != expected[name]:
            raise ValueError(f"F6D_D SHA-256 mismatch: {name}")


def install_candidate(sdk: Path, archive: Path) -> None:
    profile = approved(CANDIDATE)
    target = sdk / profile["directory"]
    if sha256(archive) != profile["archive_sha256"]:
        raise ValueError("Unrecognized F6D_D test ZIP. Use the approved original archive.")
    if target.exists():
        verify_files(target, profile["files"])
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve() != target.parent:
        raise ValueError("F6D_D install location is redirected.")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".f6d-d-") as staging, zipfile.ZipFile(archive) as bundle:
        stage = Path(staging) / target.name
        files = [entry.filename for entry in bundle.infolist() if not entry.is_dir()]
        expected = {f"F6D_D/{name}" for name in profile["files"]}
        if len(set(files)) != len(files) or set(files) != expected:
            raise ValueError("Unexpected F6D_D archive contents.")
        for name in profile["files"]:
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(f"F6D_D/{name}") as source, path.open("wb") as stream:
                shutil.copyfileobj(source, stream)
        verify_files(stage, profile["files"])
        stage.rename(target)


def partitions(path: Path, modem: str) -> dict[str, tuple[str, int, int, int, int]]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if [line for line in lines if line.startswith("Board Name:")] != [f"Board Name: {modem}"]:
        raise ValueError(f"Expected a {modem} partition map.")
    rows = {}
    for line in lines:
        if not line.startswith("\u2502"):
            continue
        columns = [part.strip() for part in line.split("\u2502")[1:-1]]
        if columns == ["Partition Name", "Type", "Start", "Size", "VStart", "VSize"]:
            continue
        if len(columns) != 6 or any(not cell.lower().startswith("0x") for cell in columns[2:]):
            raise ValueError(f"Malformed partition entry in {path.name}: {line}")
        key, kind, *numbers = columns
        if not key or key in rows:
            raise ValueError(f"Missing or duplicate partition name: {key}")
        rows[key] = (kind, *(int(cell, 16) for cell in numbers))
    return rows


def custom_geometry(native: dict, custom: dict) -> tuple[int, int, int]:
    if custom.keys() != native.keys():
        raise ValueError("The custom layout must contain every partition in the selected base.")
    for name, entry in native.items():
        if name not in {"appsdk", "fs"} and custom[name] != entry:
            raise ValueError(f"The custom layout changes a fixed partition: {name}")

    kind, raw, capacity, xip, vcapacity = custom["appsdk"]
    fs_kind, fs, fs_size, fs_xip, fs_vsize = custom["fs"]
    native_app = native["appsdk"]
    native_fs = native["fs"]
    if (kind, raw, xip) != (native_app[0], native_app[1], native_app[3]):
        raise ValueError("The custom layout must preserve the application start and address mapping.")
    if fs_kind != native_fs[0]:
        raise ValueError("The custom layout must preserve the filesystem partition type.")
    if (capacity < FLASH_SECTOR or fs_size < MIN_FILESYSTEM
            or capacity % FLASH_SECTOR or fs % FLASH_SECTOR or fs_size % FLASH_SECTOR):
        raise ValueError("APP and filesystem must be sector aligned and leave at least 8 KiB for the filesystem.")
    if (capacity != vcapacity or fs_size != fs_vsize or fs_xip != fs + FLASH_XIP_OFFSET
            or raw + capacity != fs or fs + fs_size != native_fs[1] + native_fs[2]):
        raise ValueError("The custom layout must move only the boundary between APP and internal filesystem.")
    return capacity, fs, fs_size


def resolve_profile(sdk: Path, profile_id: str, product: str, partition_layout: Path | None = None) -> dict:
    sdk = sdk.resolve()
    if product == "hm-pro":
        if profile_id != DEFAULT:
            raise ValueError("HM Pro requires the native F9D_D OpenKit base.")
        modem = "NT26F9D0"
        relative = Path("components/basePkg/F9D_D")
        profile = {"suffix": "", "legacy_socket": True, "symbols": {}, "files": {}}
        for name, expected_hash in HM_MAP_HASHES.items():
            if sha256(sdk / relative / name) != expected_hash:
                raise ValueError(f"Native F9D_D map SHA-256 mismatch: {name}")
    else:
        modem = "NT26F6D0"
        profile = approved(profile_id)
        relative = Path(profile["directory"])
        verify_files(sdk / relative, profile["files"])

    base = sdk / relative
    rows = partitions(base / "partition_info.txt", modem)
    images = [((relative / filename).as_posix(), *rows[key][3:])
              for key, filename in IMAGES]
    _, app_raw, app_capacity, app_lna, app_vcap = rows["appsdk"]
    _, fs_raw, fs_size, _, _ = rows["fs"]
    _, ram_start, ram_size, _, _ = rows["appsdkRam"]
    adjust = CODE_ADJUST[product]
    if app_raw + app_capacity != fs_raw or app_capacity != app_vcap or fs_size <= adjust:
        raise ValueError("Unexpected APP/filesystem geometry in the selected base.")

    effective_app = app_capacity + adjust
    effective_fs = (fs_raw + adjust, fs_size - adjust)
    layout_suffix = ""
    if partition_layout is not None:
        custom = partitions(sdk / partition_layout, modem)
        effective_app, fs, size = custom_geometry(rows, custom)
        effective_fs = (fs, size)
        adjust = effective_app - app_capacity
        identity = f"{product}:{profile_id}:{app_lna:x}:{effective_app:x}:{fs:x}:{size:x}"
        layout_suffix = "_layout_" + hashlib.sha256(identity.encode("ascii")).hexdigest()[:16]

    return {
        "base": base, "directory": relative.as_posix(), "profile": profile_id,
        "suffix": profile["suffix"] + layout_suffix, "layout_suffix": layout_suffix, "adjust": adjust,
        "images": images, "app_native": (app_lna, app_capacity), "fs_native": (fs_raw, fs_size),
        "app": (app_lna, effective_app), "filesystem": effective_fs, "ram": (ram_start, ram_size),
        "legacy_socket": profile["legacy_socket"], "symbols": profile["symbols"], "files": profile["files"],
    }


def make_variables(plan: dict) -> str:
    app, capacity = plan["app_native"]
    fs, fs_size = plan["fs_native"]
    code_adjust = hex(plan["adjust"])
    if plan["adjust"] < 0:
        # The vendor packer accepts subtraction, but cannot parse unary minus.
        code_adjust = "0x0" + code_adjust
    values = {f"{key}_SHA": plan["files"][file] for key, file in LIBRARIES.items() if file in plan["files"]}
    values.update({
        "DIR": plan["directory"], "APP_LNA": hex(app), "APP_CAPACITY": hex(capacity),
        "FS_ADDR": hex(fs), "FS_SIZE": hex(fs_size), "CODE_ADJUST": code_adjust,
        "RAM_ADDR": hex(plan["ram"][0]), "RAM_SIZE": hex(plan["ram"][1]),
        "LAYOUT_SUFFIX": plan["layout_suffix"],
        "EFFECTIVE_APP_CAPACITY": hex(plan["app"][1]),
        "EFFECTIVE_FS_ADDR": hex(plan["filesystem"][0]), "EFFECTIVE_FS_SIZE": hex(plan["filesystem"][1]),
        "LEGACY_SOCKET_CB": "y" if plan["legacy_socket"] else "n",
        "AUDIO_LINK_BINDINGS": " ".join(
            f"-Wl,--defsym={key}={address}" for key, address in plan["symbols"].items()),
    })
    return "".join(f"override TIRTC_BASE_{key} := {value}\n" for key, value in values.items())


def main() -> int:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("sdk", type=Path)
    args.add_argument("profile")
    args.add_argument("product", choices=CODE_ADJUST)
    args.add_argument("--partition-layout", type=Path)
    outputs = args.add_mutually_exclusive_group()
    outputs.add_argument("--make-output", type=Path)
    outputs.add_argument("--layout-suffix", action="store_true")
    options = args.parse_args()
    try:
        plan = resolve_profile(options.sdk, options.profile, options.product, options.partition_layout)
        if options.layout_suffix:
            print(plan["layout_suffix"])
        elif options.make_output:
            if plan["layout_suffix"] and not options.make_output.parent.name.endswith(plan["layout_suffix"]):
                raise ValueError("Custom layout changed during build selection; rerun the build.")
            output = options.make_output
            payload = make_variables(plan).encode("ascii")
            if not output.is_file() or output.read_bytes() != payload:
                output.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(payload)
                try:
                    temp.replace(output)
                finally:
                    temp.unlink(missing_ok=True)
        else:
            print(json.dumps(plan, default=str))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(f"OpenKit base profile error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
