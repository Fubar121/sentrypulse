# Signed APT repository setup

This toolkit prepares a GitHub Pages repository for `Fubar121/sentrypulse`.

1. Create a dedicated signing key locally: `gpg --quick-generate-key "SentryPulse Archive <Fubar121@users.noreply.github.com>" rsa4096 sign 2y`.
2. Export the public key to `repository/public/sentrypulse-archive-keyring.gpg`. Never commit the private key.
3. Copy release `.deb` files into `repository/incoming/`.
4. Run `repository/build-repo.sh KEY_FINGERPRINT`.
5. Publish `repository/public/` with GitHub Pages or a separate `sentrypulse-repository` repository.

The generated repository uses `signed-by=` and does not use deprecated `apt-key`.
