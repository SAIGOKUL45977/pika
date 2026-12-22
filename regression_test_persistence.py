"""Clean-checkout compatibility command for the isolated persistence regression."""
import unittest


def main():
    suite = unittest.defaultTestLoader.loadTestsFromName(
        'test_run_status.RunStatusTests.test_delivered_internship_write_failure_is_reported')
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
