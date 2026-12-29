"""Fixtures shared by the tests of every document stage."""

import csv

import pytest


@pytest.fixture
def csv_field_limit():
    """Python's standard CSV field limit, whatever an earlier test's library set it to.

    The limit belongs to the whole process, and ``unstructured`` raises it when it reads a CSV.
    """
    before = csv.field_size_limit(131_072)
    yield 131_072
    csv.field_size_limit(before)
