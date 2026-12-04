import ipaddress
import re
import socket
import subprocess


LAN_RANGES = tuple(ipaddress.ip_network(block) for block in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
))
MAC_INTERFACE = re.compile(r'^(?:en\d+|bridge\d+): flags=[0-9a-fA-F]+<([^>]+)>')


def lan_candidate(addresses):
    for address in addresses:
        try:
            ipv4 = ipaddress.IPv4Address(address)
        except ipaddress.AddressValueError:
            continue
        if any(ipv4 in block for block in LAN_RANGES):
            return str(ipv4)
    return ''


def mac_interface_addresses(output):
    active = False
    for line in output.splitlines():
        if line and not line[0].isspace():
            match = MAC_INTERFACE.match(line)
            active = bool(match and {'UP', 'RUNNING'} <= set(match[1].split(',')))
        elif active:
            parts = line.split()
            if len(parts) >= 2 and parts[0] == 'inet':
                yield parts[1]


def local_address(system):
    if system == 'Darwin':
        try:
            result = subprocess.run(['/sbin/ifconfig', '-a'], capture_output=True, text=True,
                                    timeout=1, check=True)
            address = lan_candidate(mac_interface_addresses(result.stdout))
            if address:
                return address
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        addresses = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return ''
    return lan_candidate(item[4][0] for item in addresses)
