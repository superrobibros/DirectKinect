"""LAN IP detection, self-signed TLS certificate generation (with IP SANs), and QR helper."""

from __future__ import annotations

import base64
import datetime
import io
import ipaddress
import json
import socket
import subprocess
from pathlib import Path
from typing import List

import qrcode
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import CERTS_DIR

VIRTUAL_ADAPTER_HINTS = (
    "vmware",
    "vmnet",
    "virtualbox",
    "vbox",
    "vethernet",
    "hyper-v",
    "tailscale",
    "zerotier",
    "wireguard",
    "nordlynx",
    "loopback",
    "bluetooth",
    "wsl",
    "docker",
)


def _get_primary_route_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return ""


def discover_lan_ips() -> List[dict]:
    """Return list of {ip, label, preferred} prioritizing real Wi-Fi/Ethernet adapters."""
    found: List[dict] = []
    seen = set()

    # Query Windows network adapters via PowerShell for friendly interface names
    try:
        ps = (
            "Get-NetIPAddress -AddressFamily IPv4 | "
            "Where-Object { $_.IPAddress -notmatch '^(127\\.|169\\.254\\.)' } | "
            "Select-Object InterfaceAlias, IPAddress | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            if isinstance(data, dict):
                data = [data]
            for item in data:
                ip = str(item.get("IPAddress", "")).strip()
                alias = str(item.get("InterfaceAlias", "")).strip()
                if not ip or ip in seen:
                    continue
                seen.add(ip)
                low = alias.lower()
                is_virtual = any(h in low for h in VIRTUAL_ADAPTER_HINTS) or ip.startswith("100.")
                found.append({
                    "ip": ip,
                    "label": alias or ip,
                    "is_virtual": is_virtual,
                })
    except Exception:
        pass

    route_ip = _get_primary_route_ip()
    if route_ip and route_ip not in seen and not route_ip.startswith("127."):
        found.insert(0, {"ip": route_ip, "label": "Primary Route", "is_virtual": False})
        seen.add(route_ip)

    if not found:
        try:
            hostname_ip = socket.gethostbyname(socket.gethostname())
            if hostname_ip and not hostname_ip.startswith("127."):
                found.append({"ip": hostname_ip, "label": "Local Host", "is_virtual": False})
        except Exception:
            pass

    if not found:
        found.append({"ip": "127.0.0.1", "label": "Localhost", "is_virtual": True})

    # Sort: non-virtual + matching route_ip first, then Wi-Fi/Ethernet, then virtual
    def sort_key(entry: dict) -> tuple:
        low = entry["label"].lower()
        is_route = entry["ip"] == route_ip
        is_wifi_or_eth = ("wi-fi" in low or "wifi" in low or "ethernet" in low)
        return (
            1 if entry["is_virtual"] else 0,
            0 if is_route else 1,
            0 if is_wifi_or_eth else 1,
            entry["ip"],
        )

    found.sort(key=sort_key)
    for idx, entry in enumerate(found):
        entry["preferred"] = idx == 0
    return found


def ensure_tls_cert(ips: List[str]) -> tuple[Path, Path]:
    """Generate (or reuse) a self-signed cert covering all local LAN IPs + localhost."""
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    cert_path = CERTS_DIR / "directkinect.crt"
    key_path = CERTS_DIR / "directkinect.key"
    meta_path = CERTS_DIR / "cert_ips.json"

    normalized_ips = sorted({ip for ip in ips if ip} | {"127.0.0.1"})

    if cert_path.exists() and key_path.exists() and meta_path.exists():
        try:
            saved = json.loads(meta_path.read_text(encoding="utf-8"))
            if saved.get("ips") == normalized_ips:
                return cert_path, key_path
        except Exception:
            pass

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DirectKinect Local"),
        x509.NameAttribute(NameOID.COMMON_NAME, normalized_ips[0] if normalized_ips else "DirectKinect"),
    ])

    san_entries: list = [
        x509.DNSName("localhost"),
        x509.DNSName(socket.gethostname()),
    ]
    for ip_str in normalized_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    meta_path.write_text(json.dumps({"ips": normalized_ips}, indent=2), encoding="utf-8")
    return cert_path, key_path


def make_qr_pil(text: str, size: int = 160):
    from PIL import Image

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=2,
    )
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff").convert("RGB")
    return img.resize((size, size), Image.Resampling.NEAREST)


def make_qr_data_url(text: str) -> str:
    img = make_qr_pil(text, size=220)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def request_firewall_allow(port: int = 8766) -> tuple[bool, str]:
    """Prompt UAC once to allow DirectKinect HTTPS port & executable through Windows Firewall."""
    import ctypes
    import sys

    py_exe = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        exes = [str(py_exe)]
    else:
        venv_dir = py_exe.parent
        base_dir = Path(sys.base_prefix)
        exes = sorted({
            str(p)
            for p in (
                py_exe,
                venv_dir / "python.exe",
                venv_dir / "pythonw.exe",
                base_dir / "python.exe",
                base_dir / "pythonw.exe",
            )
            if p.exists()
        })

    ps_lines = [
        "Remove-NetFirewallRule -DisplayName 'DirectKinect*' -ErrorAction SilentlyContinue",
        f"New-NetFirewallRule -DisplayName 'DirectKinect Phone Camera (TCP {port})' -Direction Inbound -Action Allow -Protocol TCP -LocalPort {port} -Profile Any | Out-Null",
    ]
    for exe in exes:
        esc = exe.replace("'", "''")
        # Remove conflicting Windows auto-generated Block rules on python.exe/pythonw.exe
        ps_lines.append(
            f"Get-NetFirewallRule -Direction Inbound -Action Block -ErrorAction SilentlyContinue | "
            f"Where-Object {{ ($_ | Get-NetFirewallApplicationFilter).Program -ieq '{esc}' }} | "
            f"Remove-NetFirewallRule -ErrorAction SilentlyContinue"
        )
        ps_lines.append(
            f"New-NetFirewallRule -DisplayName 'DirectKinect App ({Path(exe).name})' -Direction Inbound -Action Allow -Program '{esc}' -Profile Any | Out-Null"
        )

    ps_cmd = "; ".join(ps_lines)
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            f'-NoProfile -ExecutionPolicy Bypass -Command "{ps_cmd}"',
            None,
            0,  # SW_HIDE
        )
        if rc > 32:
            return True, f"Windows Firewall rule requested for TCP port {port}. Retry on your phone in 2 seconds."
        return False, "UAC elevation was canceled."
    except Exception as exc:
        return False, f"Could not launch firewall helper: {exc}"
