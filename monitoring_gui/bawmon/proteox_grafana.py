"""
Accesso ai dati del Proteox (oi.DECS) passando per l'API di Grafana.

Le query vengono inviate a Grafana (/api/ds/query) con le credenziali Grafana.
Server disponibili: "elsa", "olaf", "anna" (stesse credenziali su tutti).

Uso:
    from proteox_grafana import ProteoxGrafana
    pg = ProteoxGrafana("olaf", user="...", password="...")

    mc = pg.get("mixing chamber", "2026-11-05 05:00", "2026-11-05 10:30")   # pd.Series
    df = pg.get(["mixing chamber", "still", "mixing chamber heater"],
                "2026-11-04", "2026-11-05", every="1min")                   # pd.DataFrame

    pg.find("pressure")          # cerca canali per parola chiave
    pg.channels                  # tutte le colonne disponibili
    pg.ALIASES                   # nomi brevi predefiniti

Copiato senza modifiche dalla GUI del monitor BAW (repo sloppate, gui/src/proteox_grafana.py,
commit 391a55c). Fa solo letture (SELECT tramite /api/ds/query): non scrive nulla sul criostato.
"""
from __future__ import annotations

import difflib

import pandas as pd
import requests

SERVERS = {
    "elsa": "http://elsa.mib.infn.it:3000",
    "olaf": "http://olaf.mib.infn.it:3000",
    "anna": "http://anna.mib.infn.it:3000",
}
TZ = "Europe/Rome"
MAIN_TABLE = "measurementdataentries"
NS_PER_MS = 1_000_000   # la colonna `timestamp` è in nanosecondi (epoch UTC)

# Nomi brevi -> colonna del database
ALIASES = {
    # temperature
    "mixing chamber":         "_dri_mix_cl_dri_mix_s_temperature_temperature",
    "cold plate":             "_dri_cld_s_temperature_temperature",
    "still":                  "_dri_stl_s_temperature_temperature",
    "pt2 dri":                "_dri_pt2_s_temperature_temperature",
    "pt1 dri":                "_dri_pt1_s_temperature_temperature",
    "pt2 ptr1":               "_ptr1_pt2_s_temperature_temperature",
    "pt1 ptr1":               "_ptr1_pt1_s_temperature_temperature",
    "gas gap heat switch":    "_srb_ggs_cl_srb_ggs_s_temperature_temperature",
    # resistenze termometri
    "mixing chamber resistance": "_dri_mix_cl_dri_mix_s_resistance_resistance",
    "cold plate resistance":     "_dri_cld_s_resistance_resistance",
    "still resistance":          "_dri_stl_s_resistance_resistance",
    # heater e setpoint
    "mixing chamber heater":  "_dri_mix_cl_dri_mix_h_power_actual_power",
    "mixing chamber heater demanded": "_dri_mix_cl_dri_mix_h_power_demanded_power",
    "mixing chamber setpoint": "_dri_mix_cl_setpoint_setpoint",
    "still heater":           "_dri_stl_h_power_actual_power",
    "gas gap heat switch heater": "_srb_ggs_cl_srb_ggs_h_power_actual_power",
    # pressioni e flusso
    "ovc pressure":           "_ovc_pg_01_pressure_pressure",
    "p1": "_3cl_pg_01_pressure_pressure", "p2": "_3cl_pg_02_pressure_pressure",
    "p3": "_3cl_pg_03_pressure_pressure", "p4": "_3cl_pg_04_pressure_pressure",
    "p5": "_3cl_pg_05_pressure_pressure", "p6": "_3cl_pg_06_pressure_pressure",
    "flow":                   "_3cl_fm_01_flow_flow",
    # pulse tube
    "ptr high pressure":      "_3cl_ptr_3cl_ptr_01_high_side_pressure_pressure",
    "ptr low pressure":       "_3cl_ptr_3cl_ptr_01_low_side_pressure_pressure",
}
# anche i nomi delle serie di Grafana (es. "DRI-MIX-S") funzionano come alias
ALIASES.update({
    "DRI-MIX-S": ALIASES["mixing chamber"], "DRI-MIX-H": ALIASES["mixing chamber heater"],
    "DRI-STL-S": ALIASES["still"], "DRI-STL-H": ALIASES["still heater"],
    "DRI-CLD-S": ALIASES["cold plate"],
    "DRI-PT1-S": ALIASES["pt1 dri"], "DRI-PT2-S": ALIASES["pt2 dri"],
    "PTR1-PT1-S": ALIASES["pt1 ptr1"], "PTR1-PT2-S": ALIASES["pt2 ptr1"],
    "SRB-GGS-S": ALIASES["gas gap heat switch"], "SRB-GGS-H": ALIASES["gas gap heat switch heater"],
})
_ALIAS_LOWER = {k.lower(): v for k, v in ALIASES.items()}


def _to_ms(t) -> int:
    ts = pd.Timestamp(t)
    if ts.tzinfo is None:
        ts = ts.tz_localize(TZ, ambiguous=True, nonexistent="shift_forward")
    return int(ts.timestamp() * 1000)


class ProteoxGrafana:
    ALIASES = ALIASES
    SERVERS = SERVERS

    def __init__(self, server: str, user: str | None = None, password: str | None = None,
                 session_cookie: str | None = None,
                 datasource_name: str = "local", timeout: float = 120):
        """
        server         : "elsa", "olaf" o "anna"
        user, password : credenziali Grafana
        session_cookie : in alternativa, il cookie "grafana_session" preso dal browser
        """
        key = str(server).lower().strip()
        if key not in SERVERS:
            raise ValueError(f"Server sconosciuto: '{server}'. "
                             f"Scegli tra: {', '.join(SERVERS)}")
        self.server = key
        self.base = SERVERS[key]
        self.timeout = timeout
        self.s = requests.Session()
        if session_cookie:
            self.s.cookies.set("grafana_session", session_cookie)
        elif user and password:
            r = self._request("post", "/login", json={"user": user, "password": password})
            if r.status_code != 200:
                raise PermissionError(f"Login Grafana su {key} fallito: "
                                      f"utente o password errati (HTTP {r.status_code}).")
        else:
            raise ValueError("Servono user e password di Grafana (oppure session_cookie).")
        settings = self._get("/api/frontend/settings")
        self.grafana_version = settings.get("buildInfo", {}).get("version")
        if datasource_name not in settings.get("datasources", {}):
            raise KeyError(f"Data source '{datasource_name}' non trovata su {key}.")
        ds = settings["datasources"][datasource_name]
        self.ds_id, self.ds_uid = ds.get("id"), ds.get("uid")
        self._channels = None
        self._tables = None

    # ------------------------------------------------------------------ HTTP / SQL
    def _request(self, method, path, **kw):
        try:
            return self.s.request(method, self.base + path, timeout=self.timeout, **kw)
        except requests.ConnectionError as e:
            raise ConnectionError(f"Grafana su {self.server} ({self.base}) non raggiungibile: "
                                  f"controlla la rete o la VPN.") from e

    def _get(self, path):
        r = self._request("get", path)
        if r.status_code in (401, 403):
            raise PermissionError(f"Accesso negato da Grafana su {self.server} "
                                  f"(HTTP {r.status_code}): credenziali o cookie non validi.")
        r.raise_for_status()
        return r.json()

    def sql(self, raw_sql: str) -> pd.DataFrame:
        """Esegue una query SQL (formato tabella) e restituisce un DataFrame."""
        q = {"refId": "A", "rawSql": raw_sql, "format": "table",
             "datasourceId": self.ds_id,
             "datasource": {"uid": self.ds_uid, "type": "postgres"}}
        r = self._request("post", "/api/ds/query", json={"queries": [q]})
        if r.status_code >= 400:
            raise RuntimeError(f"Grafana {r.status_code}: {r.text[:500]}")
        res = r.json()["results"]["A"]
        if res.get("error"):
            raise RuntimeError(res["error"])
        frames = res.get("frames", [])
        if not frames:
            return pd.DataFrame()
        fr = frames[0]
        names = [f["name"] for f in fr["schema"]["fields"]]
        values = fr.get("data", {}).get("values", [[] for _ in names])
        return pd.DataFrame(dict(zip(names, values)))

    # ------------------------------------------------------------------ metadati
    @property
    def tables(self) -> list[str]:
        """Tabelle con le misure: principale + eventuali archivi."""
        if self._tables is None:
            df = self.sql("""SELECT table_name FROM information_schema.tables
                             WHERE table_schema='public' AND table_type='BASE TABLE'
                               AND (table_name='measurementdataentries'
                                    OR table_name LIKE 'archivedmeasurements_%')
                             ORDER BY table_name""")
            self._tables = df["table_name"].tolist()
        return self._tables

    @property
    def channels(self) -> list[str]:
        """Tutte le colonne-canale della tabella principale."""
        if self._channels is None:
            df = self.sql(f"""SELECT column_name FROM information_schema.columns
                              WHERE table_name='{MAIN_TABLE}'
                              ORDER BY ordinal_position""")
            self._channels = [c for c in df["column_name"] if c not in ("id", "timestamp")]
        return self._channels

    def find(self, keyword: str) -> list[str]:
        """Canali il cui nome contiene la parola chiave (case-insensitive)."""
        k = keyword.lower().replace(" ", "_").replace("-", "_")
        return [c for c in self.channels if k in c]

    def resolve(self, channel: str) -> str:
        """Alias, nome serie Grafana o nome colonna -> nome colonna validato."""
        col = _ALIAS_LOWER.get(channel.lower().strip(), channel)
        if col not in self.channels:
            raise KeyError(f"Canale sconosciuto su {self.server}: '{channel}'. "
                           + self._suggest(channel))
        return col

    def _suggest(self, channel: str) -> str:
        """Nomi simili a `channel` tra alias e colonne, per il messaggio d'errore."""
        key = channel.lower().strip()
        names = [a for a in ALIASES if a.islower()] + self.channels
        close = difflib.get_close_matches(key, names, n=5, cutoff=0.6)
        close += [c for c in self.find(channel) if c not in close]
        if close:
            return "Forse intendevi: " + ", ".join(f"'{c}'" for c in close[:5]) + "?"
        return "Usa .find('parola') o .channels per l'elenco dei canali."

    def time_range(self, table: str = MAIN_TABLE) -> tuple[pd.Timestamp, pd.Timestamp]:
        # ORDER BY + LIMIT usa l'indice su timestamp (min/max/count su tutta la tabella
        # possono andare in timeout sul proxy)
        a = self.sql(f"SELECT timestamp / {NS_PER_MS} AS t FROM {table} ORDER BY timestamp ASC LIMIT 1")
        b = self.sql(f"SELECT timestamp / {NS_PER_MS} AS t FROM {table} ORDER BY timestamp DESC LIMIT 1")
        conv = lambda v: pd.Timestamp(int(v), unit="ms", tz="UTC").tz_convert(TZ)
        return conv(a["t"][0]), conv(b["t"][0])

    # ------------------------------------------------------------------ dati
    def get(self, channels, start, stop=None, every: str | None = None,
            chunk: str = "7D", names: str = "alias"):
        """
        Serie temporali tra `start` e `stop` (ora locale se senza fuso orario).

        channels : str o lista di str (alias, nome serie Grafana o nome colonna)
        stop     : default = adesso
        every    : es. "10s", "1min", "1h" -> media su intervalli (calcolata nel DB);
                   None = risoluzione piena
        chunk    : ampiezza dei blocchi in cui viene spezzata la query
        names    : "alias" (nomi come richiesti) o "column" (nomi colonna)

        Restituisce pd.Series per un canale, pd.DataFrame per più canali,
        con indice DatetimeIndex in Europe/Rome.
        """
        single = isinstance(channels, str)
        req = [channels] if single else list(channels)
        cols = [self.resolve(c) for c in req]
        t0 = _to_ms(start)
        t1 = _to_ms(stop if stop is not None else pd.Timestamp.now(tz=TZ))
        if t1 <= t0:
            raise ValueError("stop deve essere successivo a start")
        step = int(pd.Timedelta(chunk).total_seconds() * 1000)
        bucket = int(pd.Timedelta(every).total_seconds() * 1000) if every else None

        if bucket:
            sel = ", ".join(f'avg({c}) AS "{c}"' for c in cols)
            tcol = f"(timestamp / {NS_PER_MS} / {bucket}) * {bucket}"
            tail = "GROUP BY 1 ORDER BY 1"
        else:
            sel = ", ".join(cols)
            tcol, tail = f"timestamp / {NS_PER_MS}", "ORDER BY 1"

        parts = []
        for table in self.tables:
            for a in range(t0, t1, step):
                b = min(a + step, t1)
                # timestamp nel DB è in nanosecondi; lo restituiamo in ms
                df = self.sql(f"SELECT {tcol} AS ts_ms, {sel} FROM {table} "
                              f"WHERE timestamp >= {a * NS_PER_MS} "
                              f"AND timestamp < {b * NS_PER_MS} {tail}")
                if not df.empty:
                    parts.append(df)

        if not parts:
            out = pd.DataFrame(columns=cols, index=pd.DatetimeIndex([], tz=TZ, name="time"))
        else:
            out = pd.concat(parts, ignore_index=True)
            out.index = pd.DatetimeIndex(pd.to_datetime(out.pop("ts_ms").astype("int64"),
                                                        unit="ms", utc=True)).tz_convert(TZ)
            out.index.name = "time"
            out = out[~out.index.duplicated()].sort_index()
            out = out[cols].astype(float)

        if names == "alias":
            out.columns = req
        return out.iloc[:, 0] if single else out


if __name__ == "__main__":
    import getpass
    pg = ProteoxGrafana(input(f"Server ({'/'.join(SERVERS)}): "),
                        user=input("Utente Grafana: "), password=getpass.getpass())
    print("Tabelle:", pg.tables)
    print("Dati disponibili da", *pg.time_range())
    now = pd.Timestamp.now(tz=TZ)
    mc = pg.get("mixing chamber", now - pd.Timedelta("1h"), now)
    print(f"\nMC ultima ora: {len(mc)} punti, "
          f"passo mediano {mc.index.to_series().diff().median()}")
    print(mc.tail())
