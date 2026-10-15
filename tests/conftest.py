import os

import pytest


@pytest.fixture(autouse=True)
def bypass_loopback_proxy(monkeypatch):
    """Keep local HTTP fixtures direct, including worker subprocess requests.

    Preserve proxy settings and existing exclusions for non-local services.
    monkeypatch restores the parent environment after each test.
    """
    exclusions = []
    for value in (os.environ.get('NO_PROXY', ''), os.environ.get('no_proxy', ''),
                  '127.0.0.1,localhost,::1'):
        for host in value.split(','):
            host = host.strip()
            if host and host not in exclusions:
                exclusions.append(host)
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.setenv(name, ','.join(exclusions))
