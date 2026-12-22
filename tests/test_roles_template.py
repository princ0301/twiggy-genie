from pathlib import Path


def test_roles_template_is_least_privilege_and_has_all_operational_roles() -> None:
    sql = (Path(__file__).parents[1] / "db" / "roles.sql").read_text(encoding="utf-8")
    for role in ("twiggy_runtime", "twiggy_worker", "twiggy_migrator", "twiggy_seed", "twiggy_retention"):
        assert f"CREATE ROLE {role}" in sql
        assert f"ALTER ROLE {role} NOSUPERUSER" in sql
    assert "GRANT ALL ON SCHEMA twiggy TO twiggy_runtime" not in sql
    assert "GRANT twiggy_owner TO twiggy_runtime" not in sql
    assert "ALTER SCHEMA twiggy OWNER TO twiggy_owner" in sql
    assert "REVOKE ALL ON SCHEMA public FROM PUBLIC" not in sql
    assert "REVOKE INSERT, UPDATE, DELETE, TRUNCATE" in sql
    assert "No anon/authenticated/Data API grants" in sql
