import enum
import hashlib
import io
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlparse

import ijson
import requests

from ezbeq import to_millis
from ezbeq.apis.ws import WsServer
from ezbeq.config import Config

logger = logging.getLogger('ezbeq.catalogue')

ID = 'id'
TITLE = 'title'
YEAR = 'year'
AUDIO_TYPES = 'audioTypes'
CONTENT_TYPE = 'content_type'
AUTHOR = 'author'
FILTER_AUTHOR = 'filterAuthor'
CATALOGUE_URL = 'catalogue_url'
FILTERS = 'filters'
IMAGES = 'images'
WARNING = 'warning'
SEASON = 'season'
EPISODE = 'episode'
AVS_URL = 'avs'
SORT_TITLE = 'sortTitle'
EDITION = 'edition'
NOTE = 'note'
LANGUAGE = 'language'
SOURCE = 'source'
OVERVIEW = 'overview'
THE_MOVIE_DB = 'theMovieDB'
RATING = 'rating'
GENRES = 'genres'
ALT_TITLE = 'altTitle'
CREATED_AT = 'created_at'
UPDATED_AT = 'updated_at'
DIGEST = 'digest'
COLLECTION_ID = 'collection_id'
COLLECTION = 'collection'
FORMATTED_TITLE = 'formattedTitle'
RUNTIME = 'runtime'
MV_ADJUST = 'mv'
FRESHNESS = 'freshness'
AUDIO_CODECS = 'audioCodecs'
AUDIO_CHANNEL_COUNTS = 'audioChannelCounts'

TWO_WEEKS_AGO_SECONDS = 2 * 7 * 24 * 60 * 60

FIELDS = [
    ID,
    TITLE,
    YEAR,
    AUDIO_TYPES,
    CONTENT_TYPE,
    AUTHOR,
    FILTER_AUTHOR,
    CATALOGUE_URL,
    FILTERS,
    IMAGES,
    WARNING,
    SEASON,
    EPISODE,
    AVS_URL,
    SORT_TITLE,
    EDITION,
    NOTE,
    LANGUAGE,
    SOURCE,
    OVERVIEW,
    THE_MOVIE_DB,
    RATING,
    GENRES,
    ALT_TITLE,
    CREATED_AT,
    UPDATED_AT,
    DIGEST,
    COLLECTION_ID,
    COLLECTION,
    RUNTIME,
    MV_ADJUST,
    FORMATTED_TITLE,
    AUDIO_CODECS,
    AUDIO_CHANNEL_COUNTS,
]


LIST_FIELDS = [
    AUDIO_TYPES,
    IMAGES,
    WARNING,
    GENRES,
    AUDIO_CHANNEL_COUNTS,
    AUDIO_CODECS
]


IGNORE_FIELDS = [FILTERS, DIGEST]

UI_FIELDS = [x for x in FIELDS if x not in IGNORE_FIELDS]

META_FIELDS = [
    AUDIO_TYPES,
    AUTHOR,
    FILTER_AUTHOR,
    CONTENT_TYPE,
    LANGUAGE,
    YEAR
]

FIELDS_STR = ','.join(FIELDS)
UI_FIELDS_STR = ','.join(UI_FIELDS)


class CatalogueEntry:

    def __init__(self, idx: str, vals: dict):
        self.id = idx
        self.title = vals.get(TITLE, '')
        y = 0
        try:
            y = int(vals.get(YEAR, 0))
        except ValueError:
            logger.error(f"Invalid year {vals.get(YEAR, 0)} in {self.title}")
        self.year = y

        def split_list(v):
            return v[1:-1].split('|') if isinstance(v, str) else v

        self.audio_types = split_list(vals.get(AUDIO_TYPES, []))
        self.audio_codecs = split_list(vals.get(AUDIO_CODECS, []))
        self.audio_channel_counts = split_list(vals.get(AUDIO_CHANNEL_COUNTS, []))
        self.content_type = vals.get(CONTENT_TYPE, 'film')
        self.author = vals.get(AUTHOR, '')
        self.filter_author = vals.get(FILTER_AUTHOR, '')
        self.catalogue_url = vals.get(CATALOGUE_URL, '')
        f = vals.get(FILTERS, [])
        self.filters = json.loads(f) if isinstance(f, str) else f
        self.images = split_list(vals.get(IMAGES, []))
        self.warning = split_list(vals.get(WARNING, []))
        self.season = vals.get(SEASON, '')
        self.episodes = vals.get(EPISODE, '')
        self.avs_url = vals.get(AVS_URL, '')
        self.sort_title = vals.get(SORT_TITLE, '')
        self.edition = vals.get(EDITION, '')
        self.note = vals.get(NOTE, '')
        self.language = vals.get(LANGUAGE, '')
        self.source = vals.get(SOURCE, '')
        self.overview = vals.get(OVERVIEW, '')
        self.the_movie_db = vals.get(THE_MOVIE_DB, '')
        self.rating = vals.get(RATING, '')
        self.genres = split_list(vals.get(GENRES, []))
        self.alt_title = vals.get(ALT_TITLE, '')
        self.created_at = vals.get(CREATED_AT, 0)
        self.updated_at = vals.get(UPDATED_AT, 0)
        self.digest = vals.get(DIGEST, '')
        c = vals.get(COLLECTION, None)
        if isinstance(c, dict):
            self.collection_id = c.get('id', None)
            self.collection_name = c.get('name', None)
        elif isinstance(c, str):
            self.collection_id = vals.get(COLLECTION_ID)
            self.collection_name = c
        else:
            self.collection_id = None
            self.collection_name = None
        self.formatted_title = self.__format_title()
        try:
            r = int(vals.get(RUNTIME, 0))
        except ValueError:
            logger.error(f"Invalid runtime {vals.get('runtime', 0)} in {self.title}")
            r = 0
        self.runtime = r
        self.mv_adjust = 0.0
        if 'mv' in vals:
            v = vals['mv']
            try:
                self.mv_adjust = float(v)
            except (ValueError, TypeError):
                logger.error(f"Unknown mv_adjust value in {self.title} - {vals['mv']}")
        self.freshness = compute_freshness(self.created_at, self.updated_at)

    @staticmethod
    def __format_episodes(formatted, working):
        val = ''
        if len(formatted) > 1:
            val += ', '
        if len(working) == 1:
            val += working[0]
        else:
            val += f"{working[0]}-{working[-1]}"
        return val

    def __format_tv_meta(self):
        season = f"S{self.season}" if self.season else ''
        episodes = self.episodes.split(',') if self.episodes else None
        if episodes:
            formatted = 'E'
            if len(episodes) > 1:
                working = []
                last_value = 0
                for ep in episodes:
                    if len(working) == 0:
                        working.append(ep)
                        last_value = int(ep)
                    else:
                        current = int(ep)
                        if last_value == current - 1:
                            working.append(ep)
                        else:
                            formatted += self.__format_episodes(formatted, working)
                            working = [ep]
                        last_value = current
                if len(working) > 0:
                    formatted += self.__format_episodes(formatted, working)
            else:
                formatted += f"{self.episodes}"
            return f"{season}{formatted}"
        return season

    def __format_title(self) -> str:
        if self.content_type == 'TV':
            return f"{self.title} {self.__format_tv_meta()}"
        return self.title

    @property
    def values(self) -> tuple:
        def format_list(vals) -> str:
            return "|" + '|'.join(vals) + "|" if vals else ""

        return (
            self.id,
            self.title,
            self.year,  # int
            format_list(self.audio_types),
            self.content_type,  # 5
            self.author,
            self.filter_author,
            self.catalogue_url,
            json.dumps(self.filters),  # json
            format_list(self.images),
            format_list(self.warning),  # 10
            self.season,
            self.episodes,
            self.avs_url,
            self.sort_title,
            self.edition,  # 15
            self.note,
            self.language,
            self.source,
            self.overview,
            self.the_movie_db,  # 20
            self.rating,
            format_list(self.genres),
            self.alt_title,
            self.created_at,  # int
            self.updated_at,  # 25 int
            self.digest,
            self.collection_id,
            self.collection_name,
            self.runtime,  # int
            self.mv_adjust,  # 30 float
            self.formatted_title,
            format_list(self.audio_codecs),
            format_list(self.audio_channel_counts)
        )

    def __repr__(self):
        return f"[{self.content_type}] {self.title} / {self.audio_types} / {self.year}"


@dataclass
class Catalogue:
    count: int
    version: str
    meta: dict = None
    loaded_at: datetime = None

    @property
    def stale(self):
        now = datetime.now(self.loaded_at.tzinfo) if self.loaded_at.tzinfo else datetime.now()
        return (now - self.loaded_at) > timedelta(minutes=5)

    def json(self) -> dict:
        return {
            'version': self.version,
            'loaded': int(self.loaded_at.timestamp()),
            'count': self.count
        }

    @property
    def meta_msg(self) -> str:
        return json.dumps({'message': 'Catalogue', 'data': self.json()})


class Catalogues:
    def __init__(self, config_path: str, catalogue_url: str, ws: WsServer, refresh_seconds: float,
                 first_chunk_size: int, chunk_size: int, sync_load: bool, mmap_mb: int = 0, *,
                 on_download: Callable[[], None], sources: list[str] | None = None):
        self.__catalogue_url = catalogue_url
        self.__sources = sources
        self.__on_download = on_download
        self.__version_file = os.path.join(config_path, 'version.txt')
        self.__catalogue_file = os.path.join(config_path, 'database.json')
        self.__db = os.path.join(config_path, 'ezbeq.db')
        self.__mmap_mb = mmap_mb
        self.__chunk_sizes = (first_chunk_size, chunk_size)
        logger.info(f'[{self.__db}] Using database')
        self.__ensure_db()
        self.__refresh_interval = refresh_seconds
        self.__last_refresh_check: float = 0
        self.__ws = ws
        self.__ws.factory.init_meta_provider(lambda: self.latest.meta_msg if self.latest else None)
        self.__ws.factory.init_catalogue_loader(self.__send_chunked_catalogue)
        self.__prune_pool = None
        from twisted.internet import reactor
        reactor.addSystemEventTrigger('before', 'shutdown', self.stop)
        if sync_load:
            self.__download()
            self.__last_refresh_check = time.time()
            self.__notify_download()
        self.__catalogues = self.__load_catalogues()
        if self.__catalogues:
            self.__ws.broadcast(self.__catalogues[-1].meta_msg)
        logger.info(f'Scheduling reload to run every {self.__refresh_interval}s')
        from twisted.internet import task
        self.__reload_task = task.LoopingCall(self.__reload)
        self.__reload_task.start(self.__refresh_interval, now=True)

    def stop(self):
        if self.__reload_task.running:
            self.__reload_task.stop()
        if self.__prune_pool is not None:
            self.__prune_pool.stop()

    def __get_prune_pool(self):
        if self.__prune_pool is None:
            from twisted.python.threadpool import ThreadPool

            def daemon_thread_factory(*args, **kwargs) -> Thread:
                t = Thread(*args, **kwargs)
                t.daemon = True
                return t

            pool = ThreadPool(minthreads=1, maxthreads=1, name='catalogue-prune')
            pool.threadFactory = daemon_thread_factory
            pool.start()
            self.__prune_pool = pool
        return self.__prune_pool

    def __send_chunked_catalogue(self, sender: Callable[[str], bool]):
        catalogue = self.latest
        if not catalogue:
            return
        self.__send_next_chunk(sender, catalogue.version, catalogue.count, self.__chunk_sizes[0], 0, time.time())

    def __send_next_chunk(self, sender: Callable[[str], bool], version: str, count: int, limit: int, offset: int,
                          start: float):
        if offset >= count:
            logger.info(f'[{version}] Load complete in {to_millis(start, time.time())}ms')
            return

        def on_loaded(msg: str):
            # stop once the client has gone, it will request the catalogue again if it reconnects
            if sender(msg):
                self.__send_next_chunk(sender, version, count, self.__chunk_sizes[1], offset + limit, start)
            else:
                logger.info(f'[{version}] Load abandoned at {offset}/{count}, client disconnected')

        from twisted.internet import threads
        threads.deferToThread(lambda: self.__load_chunk(version, limit, offset)).addCallback(on_loaded)

    def __load_chunk(self, version: str, limit: int, offset: int) -> str:
        begin = time.time()
        select = f"SELECT {UI_FIELDS_STR} FROM catalogue_entry WHERE version = '{version}'"
        msg = json.dumps({
            'message': 'CatalogueEntries',
            'data': self.__fetch_entries(select, UI_FIELDS, limit, offset)
        }, ensure_ascii=False)
        logger.debug(f'Loaded chunk from {offset} to {offset + limit} in {to_millis(begin, time.time())}ms')
        return msg

    def __ensure_db(self):
        def add_column(column_name: str):
            try:
                cur.execute(f"ALTER TABLE catalogue_entry ADD COLUMN {column_name} TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column name" in str(e):  # can ignore
                    pass
                else:
                    raise

        with db_ops(self.__db) as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS catalogue_entry("
                        f"{ID} TEXT PRIMARY KEY, "
                        f"{TITLE} TEXT, "
                        f"{YEAR} INT, "
                        f"{AUDIO_TYPES} TEXT, "
                        f"{CONTENT_TYPE} TEXT, "
                        f"{AUTHOR} TEXT, "
                        f"{CATALOGUE_URL} TEXT, "
                        f"{FILTERS} TEXT, "
                        f"{IMAGES} TEXT, "
                        f"{WARNING} TEXT, "
                        f"{SEASON} TEXT, "
                        f"{EPISODE} TEXT, "
                        f"{AVS_URL} TEXT, "
                        f"{SORT_TITLE} TEXT, "
                        f"{EDITION} TEXT, "
                        f"{NOTE} TEXT, "
                        f"{LANGUAGE} TEXT, "
                        f"{SOURCE} TEXT, "
                        f"{OVERVIEW} TEXT, "
                        f"{THE_MOVIE_DB} TEXT, "
                        f"{RATING} TEXT, "
                        f"{GENRES} TEXT, "
                        f"{ALT_TITLE} TEXT, "
                        f"{CREATED_AT} INT, "
                        f"{UPDATED_AT} INT, "
                        f"{DIGEST} TEXT NOT NULL, "
                        f"{COLLECTION_ID} TEXT, "
                        f"{COLLECTION} TEXT, "
                        f"{FORMATTED_TITLE} TEXT, "
                        f"{RUNTIME} INT, "
                        f"{MV_ADJUST} FLOAT, "
                        f"version TEXT NOT NULL, "
                        f"loaded_at INT NOT NULL"
                        ");")
            add_column(AUDIO_CODECS)
            add_column(AUDIO_CHANNEL_COUNTS)
            add_column(FILTER_AUTHOR)
            cur.execute(f"CREATE INDEX IF NOT EXISTS entry_digest ON catalogue_entry ({DIGEST});")
            cur.execute("CREATE INDEX IF NOT EXISTS entry_version ON catalogue_entry (version);")
            cur.execute("CREATE TABLE IF NOT EXISTS catalogue_meta("
                        "meta_type TEXT NOT NULL, "
                        "value TEXT NOT NULL, "
                        "version TEXT NOT NULL"
                        ");")
            cur.execute("CREATE INDEX IF NOT EXISTS meta_key ON catalogue_meta (meta_type, version);")

    def __get_latest_catalogue_version(self):
        with db_ops(self.__db) as cur:
            res = cur.execute("SELECT DISTINCT version "
                              "FROM catalogue_entry "
                              "WHERE loaded_at = (SELECT max(loaded_at) FROM catalogue_entry);").fetchone()
            return res[0] if res else None

    def __load_catalogues(self) -> list[Catalogue]:
        with db_ops(self.__db) as cur:
            res = cur.execute(
                "SELECT version, MAX(loaded_at), COUNT(id) FROM catalogue_entry GROUP BY version ORDER BY MAX(loaded_at) ASC")
            catalogues = [Catalogue(row[2], row[0], loaded_at=datetime.fromtimestamp(row[1] / 1000, tz=UTC)) for row in
                          res.fetchall()]
            loaded = 0
            if catalogues:
                loaded = 1
                logger.info(f"[{self.__db}] {len(catalogues)} versions available")
                v = catalogues[-1].version
                catalogues[-1].meta = {t: self.load_meta(v, t) for t in META_FIELDS}
                if len(catalogues) > 1:
                    self.__schedule_prune(catalogues[-1].version)
                for f, vals in catalogues[-1].meta.items():
                    if not vals:
                        logger.warning(f'No meta values found for {f} in catalogue {v}, will reload from disk')
                        loaded = 2
                if os.path.exists(self.__version_file):
                    with open(self.__version_file) as f:
                        if f.read().strip() != v:
                            loaded = 0
            if loaded != 1:
                try:
                    if os.path.exists(self.__catalogue_file) and os.path.exists(self.__version_file):
                        with open(self.__version_file) as f:
                            catalogue = self.__insert_catalogue(f.read().strip(), meta_only=loaded == 2)
                            if catalogue:
                                catalogues.append(catalogue)
                except Exception:
                    logger.exception(
                        f'[{self.__db}] Failed to load catalogue at startup from {self.__catalogue_file}')
        return catalogues

    def __insert_catalogue(self, version: str, meta_only: bool = False) -> Catalogue | None:
        now = int(datetime.now(UTC).timestamp() * 1000)
        audio_types = set()
        authors = set()
        filter_authors = set()
        contenttypes = set()
        languages = set()
        years = set()
        extra_vals: tuple = (version, now)

        def insert_commit(v: list, c: int, sql: str):
            s1 = time.time()
            cur.executemany(sql, v)
            cur.connection.commit()
            s2 = time.time()
            logger.info(f'[{self.__db} / {version}] Inserted {len(v)} (of {c}) entries in {to_millis(s1, s2)}ms')

        with open(self.__catalogue_file, 'rb') as infile, db_ops(self.__db) as cur:
            if not meta_only:
                # Content versions can recur when a local edit is reverted.
                cur.execute('DELETE FROM catalogue_entry WHERE version = ?', (version,))
                cur.execute('DELETE FROM catalogue_meta WHERE version = ?', (version,))
            values = []
            count = 0
            insert_sql = f"INSERT INTO catalogue_entry({FIELDS_STR},version,loaded_at) VALUES({', '.join(['?'] * (len(FIELDS) + 2))})"
            start = time.time()
            t1 = start
            for idx, c in enumerate(ijson.items(infile, 'item', use_float=True)):
                count = count + 1
                entry = CatalogueEntry(f"{version}_{idx}", c)
                for v in entry.audio_types:
                    audio_types.add(v)
                if entry.author:
                    authors.add(entry.author)
                if entry.filter_author:
                    filter_authors.add(entry.filter_author)
                if entry.content_type:
                    contenttypes.add(entry.content_type)
                if entry.language:
                    languages.add(entry.language)
                if entry.year:
                    years.add(entry.year)
                values.append(entry.values + extra_vals)
                if len(values) % 1000 == 0 and not meta_only:
                    t2 = time.time()
                    logger.info(
                        f'[{self.__db} / {version}] Parsed {len(v)} (of {c}) entries in {to_millis(t1, t2)}ms')
                    insert_commit(values, count, insert_sql)
                    values = []
                    t1 = time.time()
            if values and not meta_only:
                insert_commit(values, count, insert_sql)
            if not meta_only:
                logger.info(
                    f'[{self.__db} / {version}] Inserted {count} entries in {to_millis(start, time.time())}ms')

            def insert_if(meta_type: str, vals: set):
                if vals:
                    s1 = time.time()
                    cur.executemany("INSERT INTO catalogue_meta VALUES(?, ?, ?)",
                                    [(meta_type, v, version) for v in vals])
                    cur.connection.commit()
                    s2 = time.time()
                    logger.info(
                        f'[{self.__db} / {version}] Inserted {len(vals)} {meta_type} entries in {to_millis(s1, s2)}ms')
                else:
                    logger.info(f'[{self.__db} / {version}] No {meta_type} entries to insert')

            insert_if(AUDIO_TYPES, audio_types)
            insert_if(AUTHOR, authors)
            insert_if(FILTER_AUTHOR, filter_authors)
            insert_if(CONTENT_TYPE, contenttypes)
            insert_if(LANGUAGE, languages)
            insert_if(YEAR, years)

            return Catalogue(count, version, {AUDIO_TYPES: audio_types, AUTHOR: authors,
                                              FILTER_AUTHOR: filter_authors, CONTENT_TYPE: contenttypes,
                                              LANGUAGE: languages, YEAR: years},
                             datetime.fromtimestamp(now / 1000, tz=UTC))

    def load_meta(self, version: str, meta_type: str) -> list[str]:
        with db_ops(self.__db) as cur:
            before = time.time()
            res = cur.execute(
                f"SELECT DISTINCT value FROM catalogue_meta WHERE version = '{version}' AND meta_type = '{meta_type}';")
            values = [row[0] for row in res.fetchmany(size=1000)]
            after = time.time()
            logger.info(f'Loaded {len(values)} {meta_type} entries from db in {to_millis(before, after)} ms')
            return values

    @property
    def latest(self) -> Catalogue | None:
        return self.__catalogues[-1] if self.loaded else None

    def find_version(self, version: str) -> Catalogue | None:
        return next((i for i in self.__catalogues if i.version == version), None)

    @property
    def loaded(self) -> bool:
        if not self.__catalogues:
            return False
        current = self.__catalogues[-1]
        return current.version != ''

    def __download(self):
        if self.__sources is None:
            downloader = DatabaseDownloader(self.__catalogue_url, self.__catalogue_file, self.__version_file)
        else:
            downloader = CatalogueSourcesDownloader(self.__sources, self.__catalogue_file, self.__version_file)
        reload_required = downloader.run()
        return downloader.version, reload_required

    def __notify_download(self):
        try:
            self.__on_download()
        except Exception:
            logger.exception('Failed to handle catalogue download')

    def __reload(self):
        now = time.time()
        last_refresh = self.__last_refresh_check
        since_last = now - last_refresh
        if since_last < 60:
            logger.debug(f'Suppressing reload check, {since_last:.3g}s since last check')
            return
        logger.info(f'Triggering reload check, {since_last:.3g}s since last check')
        self.__last_refresh_check = now
        from twisted.internet import reactor
        reactor.callInThread(self.__do_reload)

    def __do_reload(self):
        prefix = 'Rel' if self.loaded else 'L'
        logger.debug(f'{prefix}oading catalogue')
        version, reload_required = self.__download()
        self.__notify_download()
        if reload_required or not self.loaded:
            if os.path.exists(self.__catalogue_file):

                def on_cat(c):
                    if c:
                        self.__on_catalogue_update(c)

                from twisted.internet import threads
                threads.deferToThread(lambda: self.__insert_catalogue(version)).addCallback(on_cat)
            else:
                raise ValueError(f"No catalogue available at {self.__catalogue_file}")
        else:
            logger.debug(f"No {prefix.lower()}oad required")

    def __on_catalogue_update(self, catalogue: Catalogue):
        logger.info(f'Caching fresh catalogue {catalogue.version}')
        self.__catalogues.append(catalogue)
        should_prune = len(self.__catalogues) > 1
        one_day_ago = datetime.now(UTC) - timedelta(days=1)
        old_versions = [c.version for c in self.__catalogues if c.loaded_at and c.loaded_at < one_day_ago]
        self.__catalogues = [i for i in self.__catalogues if i.version not in old_versions]
        self.__ws.broadcast(catalogue.meta_msg)
        if should_prune:
            self.__schedule_prune(self.__catalogues[-1].version)

    def __schedule_prune(self, keep_version: str):
        self.__get_prune_pool().callInThread(lambda: self.__prune_entries_safe(keep_version))

    def __prune_entries_safe(self, keep_version: str):
        try:
            self.__prune_entries(keep_version)
        except Exception:
            logger.exception(f'[{self.__db}] Failed to prune entries, will retry on next reload')

    def __prune_entries(self, keep_version: str):
        min_loaded_at = int((datetime.now(UTC) - timedelta(days=1)).timestamp() * 1000)
        logger.info(
            f'Pruning catalogues older than {datetime.fromtimestamp(min_loaded_at / 1000, tz=UTC).strftime("%c")} except version {keep_version}')
        with db_ops(self.__db) as cur:
            before = time.time()
            cur.execute(
                f"DELETE FROM catalogue_entry WHERE loaded_at <= {min_loaded_at} AND version <> '{keep_version}';")
            entries_deleted = cur.rowcount
            cur.connection.commit()
            cur.execute(
                f"DELETE FROM catalogue_meta WHERE version <> '{keep_version}';")
            meta_deleted = cur.rowcount
            cur.connection.commit()
            end = time.time()
            if entries_deleted or meta_deleted:
                logger.info(f'Pruned {entries_deleted} entries and {meta_deleted} meta in {to_millis(before, end)}ms')
                before = time.time()
                # VACUUM builds a full copy of the db in temp storage, which can be ~1GB when the catalogue is updated
                # often as every version from the last day is retained, so don't hold that in memory
                cur.execute("pragma temp_store = file;")
                cur.execute("VACUUM;")
                after = time.time()
                logger.info(f'Vacuumed DB in {to_millis(before, after)} ms')
            else:
                logger.debug('Nothing to prune')

    def refresh_if_stale(self):
        if not self.loaded or self.latest.stale:
            try:
                self.__reload()
            except Exception:
                logger.exception("Failed to refresh catalogue")

    def find_by_id(self, entry_id: str, as_dict: bool = False) -> CatalogueEntry | dict | None:
        return self.__find(f"{ID} = ?", entry_id, as_dict)

    def find_by_digest(self, digest: str, as_dict: bool = False) -> CatalogueEntry | dict | None:
        return self.__find(f"{DIGEST} = ?", digest, as_dict)

    def __find(self, clause: str, value: str, as_dict: bool) -> CatalogueEntry | dict | None:
        catalogue = self.latest
        if not catalogue:
            return None
        sql = (f"SELECT {FIELDS_STR} FROM catalogue_entry WHERE {clause} "
               "ORDER BY (version = ?) DESC, loaded_at DESC")
        results = self.__fetch_entries(sql, FIELDS, 1, params=(value, catalogue.version))
        if results:
            return results[0] if as_dict else CatalogueEntry(results[0][ID], results[0])
        else:
            return None

    def optimised_ids(self, profile_ids: list[str]) -> list[str]:
        """
        :param profile_ids: device catalogue profiles.
        :return: the ids of the entries in the latest catalogue which have optimised biquads in any of those profiles.
        """
        catalogue = self.latest
        if not catalogue or not profile_ids:
            return []
        # the biquad count check mirrors DeviceCatalogues.optimised_biquads which ignores mismatched entries
        sql = (f"SELECT DISTINCT c.{ID} FROM catalogue_entry c "
               f"JOIN device_entry d ON d.digest = c.{DIGEST} "
               f"WHERE c.version = ? AND d.profile IN ({', '.join(['?'] * len(profile_ids))}) "
               f"AND json_array_length(d.biquads) = json_array_length(c.{FILTERS})")
        with db_ops(self.__db) as cur:
            return [row[0] for row in cur.execute(sql, (catalogue.version, *profile_ids)).fetchall()]

    def whats_new(self, since: int, limit: int = 50) -> list[dict]:
        # Queried the same way as search()/find() rather than kept in memory - the
        # index-backed sqlite table is already the single source of truth for entry
        # data, and this is only triggered on catalogue reload (see App.jsx's `meta`
        # effect), not on a per-poll basis.
        catalogue = self.latest
        if not catalogue:
            return []
        fields = [ID, FORMATTED_TITLE, YEAR, AUTHOR, CONTENT_TYPE, AUDIO_TYPES, LANGUAGE, CREATED_AT, UPDATED_AT]
        fields_str = ', '.join(fields)
        sql = (
            f"SELECT {fields_str} FROM catalogue_entry "
            f"WHERE version = '{catalogue.version}' "
            f"AND ({CREATED_AT} >= {since} OR {UPDATED_AT} >= {since}) "
            f"ORDER BY MAX({CREATED_AT}, {UPDATED_AT}) DESC"
        )
        return self.__fetch_entries(sql, fields, limit)

    def search(self, authors: list[str], years: list[int], audio_types: list[str], content_types: list[str],
               tmdb_id: str, text: str | None, audio_codecs: list[str], audio_channel_counts: list[str],
               fields: list[str], limit: int | None) -> list[dict]:
        catalogue = self.latest
        if not catalogue:
            return []
        if fields:
            fields_str = ','.join(fields)
        else:
            fields = FIELDS
            fields_str = FIELDS_STR

        sql = f"SELECT {fields_str} FROM catalogue_entry WHERE version = '{catalogue.version}'"

        def in_clause(vals: list[str], field: str) -> str:
            filt = '"' + '","'.join(vals) + '"'
            return f'{field} IN ({filt})'

        def list_clause(vals: list[str], field: str) -> str:
            if len(vals) == 1:
                sql = f' AND {field} LIKE "%|{vals[0]}|%"'
            else:
                sql = ' AND ('
                for idx, val in enumerate(vals):
                    prefix = ' OR ' if idx != 0 else ' '
                    sql = f'{sql}{prefix}{field} LIKE "%|{val}|%"'
                sql = f'{sql})'
            return sql

        if authors:
            sql = f'{sql} AND {in_clause(authors, AUTHOR)}'
        if years:
            sql = f'{sql} AND {YEAR} IN ({",".join([str(y) for y in years])})'
        if audio_types:
            sql = f'{sql} {list_clause(audio_types, AUDIO_TYPES)}'
        if content_types:
            sql = f'{sql} AND {in_clause(content_types, CONTENT_TYPE)}'
        if tmdb_id:
            sql = f'{sql} AND {THE_MOVIE_DB} = "{tmdb_id}"'
        if text:
            t = text.lower()
            sql = (f'{sql} AND ('
                   f'LOWER({FORMATTED_TITLE}) LIKE "%{t}%" OR '
                   f'LOWER({ALT_TITLE}) LIKE "%{t}%" OR '
                   f'LOWER({COLLECTION}) LIKE "%{t}%"'
                   ')')
        if audio_codecs:
            sql = f'{sql} {list_clause(audio_codecs, AUDIO_CODECS)}'
        if audio_channel_counts:
            sql = f'{sql} {list_clause(audio_channel_counts, AUDIO_CHANNEL_COUNTS)}'

        return self.__fetch_entries(sql, fields, limit)

    def __fetch_entries(self, select: str, fields: list[str], limit: int | None, offset: int | None = None,
                        params: tuple = ()) -> list[dict]:
        if limit:
            select = f'{select} LIMIT {limit}'
        if offset:
            select = f'{select} OFFSET {offset}'

        def reformat(i, v):
            f = fields[i]
            if f in LIST_FIELDS:
                return [x for x in v[1:-1].split('|') if x] if v else []
            elif f == FILTERS:
                return json.loads(v)
            else:
                return v if v is not None else ''

        with db_ops(self.__db, mmap_size=self.__mmap_mb * 1024 * 1024) as cur:
            before = time.time()
            logger.debug(f'>>> {select}')
            entries: list[dict] = []
            res = cur.execute(select, params)
            rows = res.fetchmany(size=limit if limit else 20000)
            after_load = time.time()
            logger.debug(f'Loaded {len(rows)} entries from db in {to_millis(before, after_load)} ms')
            for row in rows:
                vals = {k: v for k, v in {fields[i]: reformat(i, r) for i, r in enumerate(row)}.items() if v}
                if UPDATED_AT in vals and CREATED_AT in vals:
                    vals[FRESHNESS] = compute_freshness(vals[CREATED_AT], vals[UPDATED_AT])
                else:
                    vals[FRESHNESS] = 'Unknown'
                # compatibility hacks
                if CONTENT_TYPE in vals:
                    vals['contentType'] = vals[CONTENT_TYPE]
                if MV_ADJUST in vals:
                    vals['mvAdjust'] = vals[MV_ADJUST]
                entries.append(vals)
            after = time.time()
            logger.debug(f'Parsed {len(entries)} entries from db in {to_millis(after_load, after)} ms, total time {to_millis(before, after)} ms')
            return entries


class CatalogueProvider:

    def __init__(self, config: Config, ws: WsServer):
        self.__device_catalogues = DeviceCatalogues(os.path.join(config.config_path, 'ezbeq.db'),
                                                    config.beqcatalogue_url,
                                                    config.load_catalogue_at_startup)
        self.__catalogues: Catalogues = Catalogues(config.config_path,
                                                   config.beqcatalogue_url,
                                                   ws,
                                                   config.catalogue_refresh_interval,
                                                   config.first_chunk_size,
                                                   config.chunk_size,
                                                   config.load_catalogue_at_startup,
                                                   config.db_mmap_mb,
                                                   on_download=self.__device_catalogues.refresh,
                                                   sources=config.catalogue_sources)

    def find(self, entry_id: str, match_on_idx: bool | None = None, as_dict: bool = False) -> (
                                                                                                  CatalogueEntry | dict) | None:
        v = None
        if match_on_idx is None or match_on_idx is True:
            v = self.__catalogues.find_by_id(entry_id, as_dict)
        if not v:
            v = self.__catalogues.find_by_digest(entry_id, as_dict)
        return v

    @property
    def catalogue(self) -> Catalogue | None:
        return self.__catalogues.latest

    @property
    def device_catalogues(self) -> 'DeviceCatalogues':
        return self.__device_catalogues

    @property
    def authors(self) -> list[str]:
        return self.__load_meta_if_present(AUTHOR)

    @property
    def filter_authors(self) -> list[str]:
        return self.__load_meta_if_present(FILTER_AUTHOR)

    @property
    def audio_types(self) -> list[str]:
        return self.__load_meta_if_present(AUDIO_TYPES)

    @property
    def content_types(self) -> list[str]:
        return self.__load_meta_if_present(CONTENT_TYPE)

    @property
    def languages(self) -> list[str]:
        return self.__load_meta_if_present(LANGUAGE)

    @property
    def years(self) -> list[str]:
        return self.__load_meta_if_present(YEAR)

    def optimised_ids(self, profile_ids: list[str]) -> list[str]:
        return self.__catalogues.optimised_ids(profile_ids)

    def whats_new(self, since: int, limit: int = 50) -> list[dict]:
        from twisted.internet import reactor
        reactor.callLater(0, self.__catalogues.refresh_if_stale)
        return self.__catalogues.whats_new(since, limit)

    def search(self, authors: list[str], years: list[int], audio_types: list[str], content_types: list[str],
               tmdb_id: str, text: str | None, audio_codecs: list[str], audio_channel_counts: list[str],
               fields: list[str], limit: int | None = 100) -> list[dict]:
        from twisted.internet import reactor
        reactor.callLater(0, self.__catalogues.refresh_if_stale)
        return self.__catalogues.search(authors, years, audio_types, content_types, tmdb_id, text, audio_codecs,
                                        audio_channel_counts, fields, limit)

    def find_by_id(self, entry_id: str) -> CatalogueEntry | dict | None:
        return self.__find_by(entry_id, self.__catalogues.find_by_id)

    def find_by_digest(self, digest: str) -> CatalogueEntry | dict | None:
        return self.__find_by(digest, self.__catalogues.find_by_digest)

    def __find_by(self, val: str, finder: Callable[[str], CatalogueEntry | dict | None]) -> (
                                                                                                      CatalogueEntry | dict) | None:
        from twisted.internet import reactor
        reactor.callLater(0, self.__catalogues.refresh_if_stale)
        return finder(val)

    def __load_meta_if_present(self, meta_type: str):
        logger.debug(f'Loading meta for {meta_type}')
        from twisted.internet import reactor
        reactor.callLater(0, self.__catalogues.refresh_if_stale)
        latest = self.__catalogues.latest
        return latest.meta[meta_type]


class CatalogueSourcesDownloader:
    """Poll sources independently and publish a single, content-versioned catalogue."""

    def __init__(self, sources: list[str], cached_db_file: str, cached_version_file: str):
        self.sources = sources
        self.database = Path(cached_db_file)
        self.version_file = Path(cached_version_file)
        self.cache_dir = self.database.parent / 'catalogue_sources'
        self.cache_dir.mkdir(exist_ok=True)
        self.version = self.version_file.read_text().strip() if self.version_file.exists() else ''

    @staticmethod
    def _write(path: Path, content: str):
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(content, encoding='utf-8')
        temporary.replace(path)

    @staticmethod
    def _validate(entries):
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError('A catalogue must be a JSON array of entry objects')
        for idx, entry in enumerate(entries):
            if entry.get(DIGEST) is not None and not isinstance(entry[DIGEST], str):
                raise ValueError('Catalogue entry digests must be strings')
            CatalogueEntry(str(idx), entry)
        return entries

    def _load_source(self, source: str) -> list[dict] | None:
        cache = self.cache_dir / (hashlib.sha256(source.encode()).hexdigest() + '.json')
        snapshot = None
        if cache.exists():
            try:
                snapshot = json.loads(cache.read_text(encoding='utf-8'))
                self._validate(snapshot['entries'])
            except (OSError, ValueError, KeyError, TypeError):
                logger.exception(f'Invalid cached catalogue source {source}')
                snapshot = None
        try:
            parsed = urlparse(source)
            revision = None
            if parsed.scheme in ('http', 'https'):
                base = source.rstrip('/') + '/'
                response = requests.get(base + 'version.txt', timeout=10)
                if response.status_code == 200:
                    revision = response.text.strip() or None
                if snapshot and revision and revision == snapshot.get('version'):
                    return snapshot['entries']
                response = requests.get(base + 'database.json', timeout=60)
                response.raise_for_status()
                entries = self._validate(response.json())
            else:
                if parsed.scheme == 'file':
                    if parsed.netloc not in ('', 'localhost'):
                        raise ValueError('Local file URLs must not specify a remote host')
                    local = Path(unquote(parsed.path))
                else:
                    local = Path(source).expanduser()
                if not local.is_absolute():
                    local = self.database.parent / local
                if local.is_dir():
                    local = local / 'database.json'
                entries = self._validate(json.loads(local.read_text(encoding='utf-8')))
            content = json.dumps({'version': revision, 'entries': entries}, ensure_ascii=False)
            if not snapshot or snapshot != {'version': revision, 'entries': entries}:
                self._write(cache, content)
            return entries
        except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
            logger.exception(f'Unable to refresh catalogue source {source}; retaining cached entries if available')
            return snapshot['entries'] if snapshot else None

    def run(self) -> bool:
        entries = []
        digests = set()
        available = False
        for source in self.sources:
            loaded = self._load_source(source)
            if loaded is None:
                continue
            available = True
            for entry in loaded:
                digest = entry.get(DIGEST)
                if digest and digest in digests:
                    continue
                if digest:
                    digests.add(digest)
                entries.append(entry)
        if not available:
            return False
        content = json.dumps(entries, ensure_ascii=False, sort_keys=True)
        version = hashlib.sha256(content.encode('utf-8')).hexdigest()
        if version == self.version and self.database.exists():
            return False
        self._write(self.database, content)
        self._write(self.version_file, version)
        self.version = version
        return True


class DatabaseDownloader:

    def __init__(self, download_url: str, cached_db_file, cached_version_file):
        self.__download_url = download_url
        if download_url[-1] != '/':
            self.__download_url = f"{download_url}/"
        self.__db_url = f"{self.__download_url}database.json"
        self.__version_url = f"{self.__download_url}version.txt"
        self.__cached_db_file = cached_db_file
        self.__cached_version_file = cached_version_file
        self.__cached_version = ''
        if os.path.exists(self.__cached_version_file) and os.path.exists(self.__cached_db_file):
            with open(self.__cached_version_file) as f:
                self.__cached_version = f.read()

    @property
    def version(self) -> str | None:
        return self.__cached_version.rstrip('\n') if self.__cached_version else self.__cached_version

    def run(self) -> bool:
        '''
        Hit the BEQ Catalogue database and compare to the local cached version.
        if there is an updated database then download it.
        '''
        remote_version = self.__get_remote_catalogue_version()
        if remote_version is None or self.__cached_version is None or remote_version != self.__cached_version:
            logger.info(f"Reloading from {self.__db_url}")
            try:
                r = requests.get(self.__db_url, allow_redirects=True)
                if r.status_code == 200:
                    logger.info(f"Writing database to {self.__cached_db_file}")
                    with open(self.__cached_db_file, 'wb') as f:
                        f.write(r.content)
                    if remote_version:
                        logger.info(f"Writing version {remote_version} to {self.__cached_version_file}")
                        with open(self.__cached_version_file, 'w') as f:
                            f.write(remote_version)
                    else:
                        logger.warning("No remote version to write")
                    self.__cached_version = remote_version
                    logger.info(f"Downloaded {self.__db_url} @ {remote_version}")
                    return True
                else:
                    logger.warning(f"Unable to download catalogue, response is {r.status_code}")
            except Exception:
                logger.exception("Unable to download catalogue, unexpected error")
        else:
            logger.info(f"No reload required {remote_version} vs {self.__cached_version}")
        return False

    def __get_remote_catalogue_version(self) -> str | None:
        '''
        gets version.txt to discover the remote catalogue version.
        :return: the version, if any.
        '''
        try:
            r = requests.get(self.__version_url, allow_redirects=True)
            if r.status_code == 200:
                txt = r.text
                return txt.strip() if txt else txt
            else:
                logger.warning(f"Unable to get {self.__version_url}, response was {r.status_code}")
        except Exception:
            logger.exception(f"Failed to get {self.__version_url}")
        return None


DB_BUSY_TIMEOUT_MILLIS = 30000


@contextmanager
def db_ops(db_name, cache_size: int | None = None, mmap_size: int | None = None):
    conn = sqlite3.connect(db_name)
    try:
        conn.execute(f'pragma busy_timeout={DB_BUSY_TIMEOUT_MILLIS};')
        if cache_size:
            conn.execute(f'pragma cache_size=-{cache_size}')
        if mmap_size:
            logger.debug(f'mmap_size={mmap_size}')
            conn.execute(f'pragma mmap_size={mmap_size}')
        conn.execute('pragma journal_mode = WAL;')
        conn.execute('pragma synchronous = normal;')
        conn.execute('pragma temp_store = memory;')
        cur = conn.cursor()
        yield cur
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()
    finally:
        conn.close()


class Freshness(enum.StrEnum):
    FRESH = 'Fresh'
    UPDATED = 'Updated'
    STALE = 'Stale'


def compute_freshness(created_at, updated_at) -> Freshness:
    now = time.time()
    if created_at >= (now - TWO_WEEKS_AGO_SECONDS):
        return Freshness.FRESH
    elif updated_at >= (now - TWO_WEEKS_AGO_SECONDS):
        return Freshness.UPDATED
    else:
        return Freshness.STALE


class LoadTester:

    def __init__(self, db_file: str):
        self.db_file = db_file
        self.chunk_sizes = [25, 50, 100, 200, 400, 800, 1600, 3200, 6400]
        self.catalogues: list[Catalogue] = []

    def run(self) -> dict:
        with db_ops(self.db_file) as cur:
            res = cur.execute("SELECT version, MAX(loaded_at), COUNT(id) "
                              "FROM catalogue_entry "
                              "GROUP BY version "
                              "ORDER BY MAX(loaded_at) DESC")
            self.catalogues = [Catalogue(row[2], row[0], loaded_at=datetime.fromtimestamp(row[1] / 1000, tz=UTC)) for row in
                               res.fetchall()]
            if not self.catalogues:
                raise ValueError("No catalogues available for testing")

        catalogue = self.catalogues[0]
        results = []
        for chunk_size in self.chunk_sizes:
            # warm up 5 times
            for i in range(5):
                offset = 0
                count, ts = self.__load(catalogue.version, offset, chunk_size)
                logger.debug(f'WARM,{chunk_size},{count},{ts},{offset}')
            # load 10 times
            res = []
            total_ts = 0
            total_count = 0
            for i in range(10):
                offset = 0
                count, ts = self.__load(catalogue.version, 0, chunk_size)
                logger.debug(f'RUN,{chunk_size},{count},{ts},{offset}')
                res += [{'count': count, 'ts': ts, 'offset': offset}]
                total_ts += ts
                total_count += count
            results.append({
                'chunk': chunk_size,
                'avg_ts': total_ts / 10,
                'max_ts': max(r['ts'] for r in res),
                'min_ts': min(r['ts'] for r in res),
                'runs': res
            })
        c1 = None
        t1 = None
        scaling = []
        for r in results:
            c2 = r['chunk']
            t2 = r['avg_ts']
            if c1 is not None:
                cm = c2 / c1
                tm = t2 / t1
                scaling.append(f'{tm / cm:.3g}')
            c1 = c2
            t1 = t2
        logger.info(f"{','.join([str(r['chunk']) for r in results])}")
        logger.info(f"{','.join([str(round(r['avg_ts'], 3)) for r in results])}")
        logger.info(f"{','.join(scaling)}")
        return {
            'total_count': sum(c.count for c in self.catalogues),
            'version': catalogue.version,
            'version_count': catalogue.count,
            'results': results
        }

    def __load(self, version: str, offset: int, limit: int) -> tuple[int, float]:
        select = f"SELECT {UI_FIELDS_STR} FROM catalogue_entry WHERE version = '{version}'"
        if limit:
            select = f'{select} LIMIT {limit}'
        if offset:
            select = f'{select} OFFSET {offset}'
        begin = time.time()
        count = 0
        logger.debug(f">>> {select}")
        with db_ops(self.db_file) as cur:
            res = cur.execute(select)
            for _ in res.fetchmany(size=limit if limit else 20000):
                count = count + 1
        end = time.time()
        return count, to_millis(begin, end, 3)


DEVICE_SCHEMA_VERSION = 1
SUPPORTED_LOADING_MODELS = frozenset({'additive-feedback-decimal17-v1'})


@dataclass(frozen=True)
class DeviceProfile:
    """
    A beqcatalogue device catalogue profile, i.e. a numerical format (rate + coefficient precision) for which
    beqcatalogue publishes optimised biquads keyed by catalogue entry digest.
    """
    id: str
    label: str
    rate: int
    storage: str
    transport: str
    revision: int
    sha256: str
    file: str
    entries: int = 0

    @staticmethod
    def from_index(vals: dict) -> 'DeviceProfile':
        return DeviceProfile(id=str(vals['id']), label=str(vals.get('label', vals['id'])), rate=int(vals['rate']),
                             storage=str(vals['storage']), transport=str(vals.get('transport', vals['storage'])),
                             revision=int(vals.get('revision', 0)), sha256=str(vals['sha256']),
                             file=str(vals.get('file', f"{vals['id']}.json")), entries=int(vals.get('entries', 0)))

    def json(self) -> dict:
        return {
            'id': self.id,
            'label': self.label,
            'rate': self.rate,
            'storage': self.storage,
            'transport': self.transport,
            'revision': self.revision,
            'sha256': self.sha256,
            'file': self.file,
            'entries': self.entries,
        }


@dataclass(frozen=True)
class ProfileRequirement:
    """
    What a device needs from the device catalogues: either a specific profile id (built in default or user
    configured) or, when no id is given, whichever published profile matches its rate and precision.
    """
    profile_id: str | None
    rate: int
    precision: str | None

    def matches(self, profile: DeviceProfile) -> bool:
        if self.profile_id:
            return profile.id == self.profile_id
        return profile.rate == self.rate and self.precision is not None and profile.storage == self.precision


class InvalidDeviceCatalogueError(Exception):
    pass


class DeviceCatalogues:
    """
    Downloads and stores the beqcatalogue device catalogues ({catalogue_url}devices/index.json and the profile files
    it lists) required by the configured devices. Entries are held in sqlite, not memory, so lookups are by
    (profile, digest) against the db.
    """

    def __init__(self, db: str, catalogue_url: str, sync_load: bool):
        base = catalogue_url if catalogue_url.endswith('/') else f'{catalogue_url}/'
        self.__base_url = f'{base}devices/'
        self.__db = db
        self.__sync_load = sync_load
        self.__requirements: set[ProfileRequirement] = set()
        self.__listeners: list[Callable[[], None]] = []
        self.__published: dict[str, DeviceProfile] = {}
        self.__lock = threading.Lock()
        self.__ensure_db()
        self.__loaded: dict[str, DeviceProfile] = self.__load_profiles_from_db()
        if self.__loaded:
            logger.info(f'Device catalogues available from db: {sorted(self.__loaded.keys())}')

    def __ensure_db(self):
        with db_ops(self.__db) as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS device_profile("
                        "id TEXT PRIMARY KEY, "
                        "meta TEXT NOT NULL"
                        ");")
            cur.execute("CREATE TABLE IF NOT EXISTS device_entry("
                        "profile TEXT NOT NULL, "
                        "digest TEXT NOT NULL, "
                        "biquads TEXT NOT NULL, "
                        "PRIMARY KEY (profile, digest)"
                        ") WITHOUT ROWID;")

    def __load_profiles_from_db(self) -> dict[str, DeviceProfile]:
        with db_ops(self.__db) as cur:
            loaded = {}
            for row in cur.execute("SELECT id, meta FROM device_profile").fetchall():
                try:
                    loaded[row[0]] = DeviceProfile.from_index(json.loads(row[1]))
                except Exception:
                    logger.exception(f'Ignoring unreadable device profile {row[0]} in db')
            return loaded

    def add_listener(self, listener: Callable[[], None]) -> None:
        """
        :param listener: called whenever the set of loaded profiles changes.
        """
        self.__listeners.append(listener)

    def __notify(self):
        for listener in self.__listeners:
            try:
                listener()
            except Exception:
                logger.exception('Device catalogue listener failed')

    def require(self, requirement: ProfileRequirement) -> None:
        with self.__lock:
            if requirement in self.__requirements:
                return
            self.__requirements.add(requirement)
        logger.info(f'Device catalogue required: {requirement}')
        if self.__sync_load:
            self.refresh()
        else:
            from twisted.internet import reactor
            reactor.callInThread(self.__refresh_safe)

    def __refresh_safe(self):
        try:
            self.refresh()
        except Exception:
            logger.exception('Failed to refresh device catalogues')

    def refresh(self) -> None:
        """
        Fetches the device catalogue index and (re)loads every required profile whose published sha256 differs from
        the one already loaded. Any failure leaves the previously loaded data in place.
        """
        with self.__lock:
            before = self.__loaded
            self.__refresh_locked()
            changed = self.__loaded is not before
        if changed:
            self.__notify()

    def __refresh_locked(self):
        requirements = set(self.__requirements)
        if not requirements:
            return
        fetched = self.__fetch_index()
        if fetched is None:
            return
        index, complete = fetched
        self.__published = index
        published = sorted(index.values(), key=lambda x: x.id)
        required: dict[str, DeviceProfile] = {}
        for r in requirements:
            # a format match uses the first matching profile, consistent with resolve()
            match = next((p for p in published if r.matches(p)), None)
            if match:
                required[match.id] = match
            else:
                logger.warning(f'No published device catalogue matches {r}')
        for p in sorted(required.values(), key=lambda x: x.id):
            loaded = self.__loaded.get(p.id)
            if loaded and loaded.sha256 == p.sha256:
                logger.debug(f'[{p.id}] Device catalogue is up to date at {p.sha256}')
                continue
            try:
                self.__load_profile(p)
            except (InvalidDeviceCatalogueError, requests.RequestException, sqlite3.Error, ijson.JSONError,
                    ValueError) as e:
                logger.error(f'[{p.id}] Unable to load device catalogue: {e}')
        # a profile no longer published has been withdrawn so stop using it, but only trust an index which was
        # read in full as a truncated or partly invalid index would otherwise wipe out good data
        if complete and index:
            for withdrawn in [k for k in self.__loaded if k not in index]:
                logger.warning(f'[{withdrawn}] Device catalogue is no longer published, removing')
                self.__delete_profile(withdrawn)

    def __fetch_index(self) -> tuple[dict[str, DeviceProfile], bool] | None:
        """
        :return: the published profiles and whether every profile in the index was valid, None if unavailable.
        """
        url = f'{self.__base_url}index.json'
        try:
            r = requests.get(url, allow_redirects=True, timeout=30)
            if r.status_code != 200:
                logger.warning(f'Unable to get {url}, response was {r.status_code}')
                return None
            index = r.json()
            if index.get('schema_version') != DEVICE_SCHEMA_VERSION:
                logger.warning(f'Unsupported device catalogue index schema {index.get("schema_version")} at {url}')
                return None
            profiles = {}
            complete = True
            for vals in index.get('profiles', []):
                try:
                    p = DeviceProfile.from_index(vals)
                    profiles[p.id] = p
                except (KeyError, ValueError, TypeError):
                    logger.warning(f'Ignoring invalid device profile in index {vals}')
                    complete = False
            return profiles, complete
        except Exception:
            logger.exception(f'Failed to get {url}')
            return None

    def __load_profile(self, profile: DeviceProfile):
        url = f'{self.__base_url}{profile.file}'
        logger.info(f'[{profile.id}] Downloading device catalogue from {url}')
        start = time.time()
        r = requests.get(url, allow_redirects=True, timeout=120)
        if r.status_code != 200:
            raise InvalidDeviceCatalogueError(f'response from {url} was {r.status_code}')
        content = r.content
        actual = hashlib.sha256(content).hexdigest()
        if actual != profile.sha256:
            raise InvalidDeviceCatalogueError(f'sha256 mismatch, expected {profile.sha256} got {actual}')
        self.__validate_header(profile, content)
        rows = []
        skipped = 0
        for digest, biquads in ijson.kvitems(io.BytesIO(content), 'entries'):
            coeffs = to_coefficients(biquads)
            if coeffs:
                rows.append((profile.id, digest, json.dumps(coeffs)))
            else:
                skipped += 1
        if skipped:
            logger.warning(f'[{profile.id}] Skipped {skipped} malformed device catalogue entries')
        with db_ops(self.__db) as cur:
            cur.execute("DELETE FROM device_entry WHERE profile = ?", (profile.id,))
            cur.executemany("INSERT OR REPLACE INTO device_entry VALUES(?, ?, ?)", rows)
            cur.execute("INSERT OR REPLACE INTO device_profile VALUES(?, ?)",
                        (profile.id, json.dumps(profile.json())))
        # replaced rather than mutated as request threads read this without holding the lock
        self.__loaded = {**self.__loaded, profile.id: profile}
        logger.info(f'[{profile.id}] Loaded {len(rows)} device catalogue entries at revision {profile.revision} '
                    f'in {to_millis(start, time.time())}ms')

    @staticmethod
    def __validate_header(profile: DeviceProfile, content: bytes):
        header = {}
        wanted = {'schema_version', 'profile', 'rate', 'loading_model'}
        for prefix, event, value in ijson.parse(io.BytesIO(content)):
            if prefix in wanted and event in ('string', 'number'):
                header[prefix] = value
                if len(header) == len(wanted):
                    break
        if header.get('schema_version') != DEVICE_SCHEMA_VERSION:
            raise InvalidDeviceCatalogueError(f'unsupported schema_version {header.get("schema_version")}')
        if header.get('loading_model') not in SUPPORTED_LOADING_MODELS:
            raise InvalidDeviceCatalogueError(f'unsupported loading_model {header.get("loading_model")}')
        if header.get('profile') != profile.id:
            raise InvalidDeviceCatalogueError(f'profile {header.get("profile")} does not match index')
        if header.get('rate') is None or int(header['rate']) != profile.rate:
            raise InvalidDeviceCatalogueError(f'rate {header.get("rate")} does not match index {profile.rate}')

    def __delete_profile(self, profile_id: str):
        with db_ops(self.__db) as cur:
            cur.execute("DELETE FROM device_entry WHERE profile = ?", (profile_id,))
            cur.execute("DELETE FROM device_profile WHERE id = ?", (profile_id,))
        self.__loaded = {k: v for k, v in self.__loaded.items() if k != profile_id}

    def resolve(self, requirement: ProfileRequirement) -> DeviceProfile | None:
        return next((p for _, p in sorted(self.__loaded.items()) if requirement.matches(p)), None)

    @property
    def loaded(self) -> list[DeviceProfile]:
        return [p for _, p in sorted(self.__loaded.items())]

    def optimised_biquads(self, profile_id: str, digest: str, expected_count: int) -> list[list[str]] | None:
        if not digest or profile_id not in self.__loaded:
            return None
        with db_ops(self.__db) as cur:
            row = cur.execute("SELECT biquads FROM device_entry WHERE profile = ? AND digest = ?",
                              (profile_id, digest)).fetchone()
        if not row:
            return None
        biquads = json.loads(row[0])
        if len(biquads) != expected_count:
            logger.warning(f'[{profile_id}] Ignoring optimised biquads for {digest}, has {len(biquads)} biquads but '
                           f'entry has {expected_count} filters')
            return None
        return biquads


def to_coefficients(biquads) -> list[list[str]] | None:
    """
    converts a device catalogue entry, [{b: [b0, b1, b2], a: [a1, a2]}, ...], into [[b0, b1, b2, a1, a2], ...] or
    None if it is malformed.
    """
    try:
        coeffs = []
        for bq in biquads:
            b = [str(v) for v in bq['b']]
            a = [str(v) for v in bq['a']]
            if len(b) != 3 or len(a) != 2:
                return None
            coeffs.append(b + a)
        return coeffs if coeffs else None
    except (KeyError, TypeError):
        return None
