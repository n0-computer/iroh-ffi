# `@number0/iroh-darwin-x64`

This is the **x86_64-apple-darwin** binary for `@number0/iroh`, for macOS on
Intel. npm installs it automatically through `@number0/iroh` on Intel Macs.

## Best-effort support

**This package is best-effort and is likely to stop working in a future
release.** Intel macOS is being phased out by the platforms we depend on, and
we have no control over that:

- **Apple** has announced the end of support for Intel Macs. macOS 26 is the
  last macOS release for them.
- **Rust** demoted `x86_64-apple-darwin` to Tier 2 in Rust 1.90. The compiler
  and standard library are still built for it, but are no longer guaranteed to
  be tested ([announcement](https://blog.rust-lang.org/2025/08/19/demoting-x86-64-apple-darwin-to-tier-2-with-host-tools/)).

We'll keep publishing this package as long as it builds and passes our tests.
When it stops working, we'll remove it rather than fix it. Removing it isn't
treated as a breaking change and may happen in any release.

On Apple silicon Macs, `@number0/iroh` uses `@number0/iroh-darwin-arm64`,
which is fully supported.
