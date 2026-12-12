import unittest


class TestScaffold(unittest.TestCase):
    def test_package_imports(self):
        import rosetta  # noqa: F401


if __name__ == "__main__":
    unittest.main()
