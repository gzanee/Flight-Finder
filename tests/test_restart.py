import os
import socket


def test_close_on_exec_marca_i_descrittori_senza_chiuderli():
    import app as portal

    listener = socket.socket()
    listener.set_inheritable(True)
    read_end, write_end = os.pipe()
    os.set_inheritable(read_end, True)
    try:
        portal.close_on_exec()
        # Still open for the threads at work (primp), closed by the exec.
        assert listener.fileno() >= 0 and not listener.get_inheritable()
        assert not os.get_inheritable(read_end)
        os.write(write_end, b"x")
        assert os.read(read_end, 1) == b"x"
    finally:
        listener.close()
        os.close(read_end)
        os.close(write_end)


def test_relaunch_non_chiude_i_descrittori_prima_dell_exec(monkeypatch):
    import app as portal

    calls = []
    monkeypatch.setattr(portal, "close_on_exec", lambda: calls.append("close_on_exec"))
    monkeypatch.setattr(portal.os, "closerange", lambda *args: calls.append("closerange"))
    monkeypatch.setattr(portal.os, "execv", lambda path, args: calls.append(("execv", args[1:])))
    portal.relaunch()
    assert calls[0] == "close_on_exec"
    assert "closerange" not in calls
    assert calls[-1][0] == "execv"
