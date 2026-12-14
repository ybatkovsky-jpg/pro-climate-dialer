"""Run every C01 test in reverse collection order; fail if collection is empty."""
import pytest


class ReverseOrder:
    def pytest_collection_modifyitems(self, items):
        assert items, "C01 collection empty"
        items.reverse()
        print("\nC01 reverse order:", [item.nodeid for item in items])


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-q", "-v", "-s", "tests/integration/test_c01_outbox.py"],
                                 plugins=[ReverseOrder()]))
