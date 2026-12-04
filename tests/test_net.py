import socket
import unittest

from core.net import port_available


class PortPreflightTest(unittest.TestCase):
    def test_busy_port_is_detected(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            self.assertFalse(port_available("127.0.0.1", port))

        self.assertTrue(port_available("127.0.0.1", port))

    def test_free_port_is_available(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.assertTrue(port_available("127.0.0.1", port))


if __name__ == "__main__":
    unittest.main()
