"""Keep DNS-SD advertisements consistent with the IPv4 HTTPS listener."""
from configparser import ConfigParser
from pathlib import Path
import sys

path = Path(sys.argv[1])
config = ConfigParser(interpolation=None)
with path.open() as source:
    config.read_file(source)
for section, values in {
    "server": {"use-ipv4": "yes", "use-ipv6": "no"},
    "publish": {"publish-addresses": "yes", "publish-aaaa-on-ipv4": "no"},
}.items():
    if not config.has_section(section):
        config.add_section(section)
    for key, value in values.items():
        config.set(section, key, value)
with path.open("w") as destination:
    config.write(destination, space_around_delimiters=False)
