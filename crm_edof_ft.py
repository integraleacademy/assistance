"""Read-only France Travail queue from the synchronized Intégrale EDOF dashboard."""
import json
import logging
import re
import sqlite3

from integrale_edof_client import gestion_origin

log = logging.getLogger(__name__)


def _validated_folders(snapshot):
    """Missing, malformed or partial lists must never clear the official queue."""
    if not isinstance(snapshot, dict):
        return None
    rows = snapshot.get("folders")
    if (not isinstance(rows, list) or type(snapshot.get("total")) is not int
            or snapshot["total"] != len(rows)):
        return None
    folders = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        ident = str(row.get("folder_id") or "")
        if not re.fullmatch(r"[0-9]{6,20}", ident) or ident in folders:
            return None
        folders[ident] = {
            key: str(row.get(key) or "").strip() for key in (
                "first_name", "last_name", "title", "filed_at", "session_start_date", "session_end_date",
            )
        }
    return folders


def publish(db, snapshot, started):
    """Keep the last complete queue during an outage or an overlapping poll."""
    if snapshot is None:
        return
    ft_folders = _validated_folders(snapshot)
    if ft_folders is None:
        log.warning("Liste FT EDOF incomplète, dernière liste valide conservée.")
        return
    db.execute("""
        INSERT INTO wedof_sync_state(sync_key,value_json,updated_at)
        VALUES ('integrale-edof-ft-pending', ?, ?)
        ON CONFLICT(sync_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
        WHERE CAST(wedof_sync_state.updated_at AS REAL) <= CAST(excluded.updated_at AS REAL)
    """, (json.dumps(ft_folders), str(started)))


def pending_folders(connect, *, details, training, date_range):
    """One row per official folder. A stable link is optional and never inferred from a name."""
    try:
        with connect() as db:
            rows = db.execute("""
                SELECT f.key AS folder_id, f.value AS fields, l.contact_id
                FROM wedof_sync_state AS queue
                LEFT JOIN json_each(queue.value_json) AS f ON TRUE
                LEFT JOIN wedof_contact_links AS l
                    ON l.resource_type='registrationFolder' AND l.resource_id=f.key
                WHERE queue.sync_key='integrale-edof-ft-pending'
                ORDER BY f.key DESC
            """).fetchall()
    except sqlite3.Error:
        log.warning("Liste des dossiers FT momentanément indisponible.")
        return None
    if not rows:
        return None
    result = []
    for row in rows:
        if row["folder_id"] is None:
            continue
        item = {"folder_id": row["folder_id"], "contact_id": row["contact_id"]}
        if details:
            fields = json.loads(row["fields"])
            course, journey = training(fields["title"])
            dates = date_range(fields["session_start_date"], fields["session_end_date"])
            item.update(
                prenom=fields["first_name"], nom=fields["last_name"],
                formation=course, desp_type=journey,
                dates_formation=dates, filed_at=fields["filed_at"],
                edof_url=gestion_origin() + "/admin/integrale-edof?section=state&group=requests&tab=ft&folder=" + row["folder_id"],
            )
        result.append(item)
    return result
