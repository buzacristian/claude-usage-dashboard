"""Scope installed Claude Swap 0.29.0 writes to the CLI pool's Keychain item.

The installed version scopes reads, but some write/delete paths still use fixed
default-profile service constants. This adapter adjusts those constants inside
this process only. No installed package or Claude binary is modified.
"""
import os
from pathlib import Path
import sys

# How long a reading stays usable while Anthropic refuses usage checks (Claude Swap's default is 2 hours).
BLOCKED_READING_TRUST_S = 5 * 3600


def configure_pool():
    from importlib.metadata import version
    if version('claude-swap') != '0.29.0':
        raise RuntimeError('The CLI pool adapter was verified with claude-swap 0.29.0. Review it before using a different release.')
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_SECURESTORAGE_CONFIG_DIR'):
        os.environ.pop(key, None)
    if sys.platform == 'win32':
        # No Keychain on Windows: Claude Code keeps its login in <config>/.credentials.json. Use the laptop's
        # own config folder and leave CLAUDE_CONFIG_DIR as it is (setting it would move .claude.json).
        pool = os.environ.get('CLAUDE_CONFIG_DIR') or str(Path.home() / '.claude')
    else:
        pool = str(Path.home() / '.claude-cli-pool')
        os.environ['CLAUDE_CONFIG_DIR'] = pool
    from claude_swap import credentials, switcher, usage_store
    if sys.platform != 'win32':
        from claude_swap.session import keychain_service_name
        scoped = keychain_service_name(pool)
        credentials.CLAUDE_CODE_KEYCHAIN_SERVICE = scoped
        switcher.CLAUDE_CODE_KEYCHAIN_SERVICE = scoped
        # Subscription-only pool: never clear or overwrite the default managed API key.
        credentials.CLAUDE_CODE_MANAGED_KEYCHAIN_SERVICE = scoped + '-unused-api-key'
    # A usage-check 429 says nothing about real quota, but after 2 hours it turned claude3 "unknown": rotation
    # failed over and could not return. The next 5-hour reset still ends the trust, as it does upstream.
    usage_store.RATE_LIMIT_TRUST_MAX_AGE_S = BLOCKED_READING_TRUST_S
    # Rotation only moves onto a fresh reading, and a blocked account never has one. Let a trusted one count.
    is_fresh = usage_store.UsageEntry.fresh

    def fresh(entry, now, ttl=usage_store.SERVE_TTL_S):
        return is_fresh(entry, now, ttl) or (entry.last_error == 'http-429' and entry.trust_extended)

    usage_store.UsageEntry.fresh = fresh
    # While the usage check answers 429, read real usage from a one-token Claude Code turn (live_usage.py).
    import live_usage
    live_usage.install()
    return pool


if __name__ == '__main__':
    configure_pool()
    from claude_swap.cli import main
    main()
