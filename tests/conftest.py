# -*- coding: utf-8 -*-
"""Подготовка тестовой базы и фикстуры."""

import os
import subprocess
import sys

import psycopg

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
APPDIR = os.path.join(ROOT, "app")
PSQL = os.environ.get(
    "ARM_PSQL",
    r"C:\Users\vimor\AppData\Local\Temp\opencode\pg\pgsql\bin\psql.exe")
PORT = os.environ.get("ARM_PGPORT", "55432")
TEST_DB = "arm_friction_test"
TEST_DSN = "host=localhost port=%s dbname=%s user=postgres" % (PORT, TEST_DB)

# DSN должен быть установлен до импорта приложения
os.environ["ARM_DSN"] = TEST_DSN

SQL_FILES = ["01_schema.sql", "02_rules.sql", "03_seed.sql", "04_views.sql"]


def _admin_conn():
    return psycopg.connect("host=localhost port=%s dbname=postgres user=postgres"
                           % PORT, autocommit=True)


def ensure_database():
    with _admin_conn() as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s",
                              (TEST_DB,)).fetchone()
        if not exists:
            conn.execute('CREATE DATABASE %s' % TEST_DB)


def run_sql_file(name):
    env = dict(os.environ, PGCLIENTENCODING="UTF8")
    path = os.path.join(ROOT, "sql", name)
    proc = subprocess.run([PSQL, "-p", PORT, "-U", "postgres", "-d", TEST_DB,
                           "-q", "-v", "ON_ERROR_STOP=1", "-f", path],
                          capture_output=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace"))


ensure_database()


def pytest_sessionstart(session):
    for name in SQL_FILES:
        run_sql_file(name)


import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def fresh_db():
    """Перед каждым тестом база приводится к исходному демонстрационному состоянию."""
    for name in SQL_FILES:
        run_sql_file(name)
    yield


@pytest.fixture
def client():
    sys.path.insert(0, APPDIR)
    import main
    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def app_module():
    sys.path.insert(0, APPDIR)
    import main
    return main


@pytest.fixture
def conn():
    with psycopg.connect(TEST_DSN) as c:
        yield c
