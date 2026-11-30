"""Remote machines: private keys in ~/.ssh are found (usual names first); other files and public keys are not."""
from legalprivacy.remoterun import find_ssh_keys


def test_finds_private_keys_only(tmp_path):
    d = tmp_path / ".ssh"
    d.mkdir()
    (d / "id_rsa").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n")
    (d / "id_ed25519").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nBBBB\n")
    (d / "work_key").write_text("-----BEGIN RSA PRIVATE KEY-----\nCCCC\n")
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAA me@host\n")
    (d / "known_hosts").write_text("host ssh-ed25519 AAAA\n")
    (d / "config").write_text("Host x\n")
    names = [p.rsplit("/", 1)[-1] for p in find_ssh_keys(d)]
    assert names == ["id_ed25519", "id_rsa", "work_key"]


def test_no_folder_is_no_keys(tmp_path):
    assert find_ssh_keys(tmp_path / "nope") == []
