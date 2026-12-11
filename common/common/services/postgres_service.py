import logging
from typing import Any, Dict, List, Optional

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None

logger = logging.getLogger("PostgresService")


class PostgresService:
    def __init__(
        self,
        conninfo: Optional[str] = None,
        host: str = "localhost",
        port: int = 5432,
        dbname: str = "mercora",
        user: str = "mercora",
        password: str = "mercora_dev_password",
    ):
        if conninfo:
            self.conninfo = conninfo
        else:
            self.conninfo = f"host={host} port={port} dbname={dbname} user={user} password={password}"

    def get_active_stores(self) -> List[Dict[str, Any]]:
        if not psycopg:
            logger.warning("psycopg is not installed. PostgresService disabled.")
            return []

        try:
            with psycopg.connect(self.conninfo, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, name, domain, country_code, currency, is_active FROM stores WHERE is_active = true ORDER BY name;"
                    )
                    return cur.fetchall()
        except Exception as e:
            logger.warning("Failed to fetch active stores from PostgreSQL: %s", e)
            return []

    def get_store_id_by_domain(self, domain: str) -> Optional[str]:
        stores = self.get_active_stores()
        clean_domain = domain.lower().replace("https://", "").replace("http://", "").split("/")[0]
        for s in stores:
            if s.get("domain", "").lower() == clean_domain:
                return str(s["id"])
        return None
