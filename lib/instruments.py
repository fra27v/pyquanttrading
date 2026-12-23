"""Instrument metadata and repository-relative storage shared by both CLIs."""
import csv
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "instruments.csv"


@dataclass(frozen=True)
class Instrument:
    id:str
    root:str
    conid:int
    exchange:str
    sec_type:str
    currency:str
    month:str


def load_catalog(path=CATALOG):
    out, folders = {}, {}
    seen = set()
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        for record in csv.DictReader(f):
            folder = (record.pop("data_dir", "") or "").strip()
            record["conid"]=int(record["conid"])
            i=Instrument(**record)
            if (not all((i.id,i.root,i.exchange,i.sec_type,i.currency)) or i.conid<=0
                or i.id in out or i.sec_type=="CONTFUT"):
                raise ValueError(f"Invalid ID or contract {i.id}")
            if folder:
                rel = Path(folder)
                if (PureWindowsPath(folder).anchor or ".." in rel.parts
                        or len(rel.parts) < 3 or rel.parts[0] != "data"):
                    raise ValueError(f"{i.id}: expected data/<category>/<instrument>")
                dest = (ROOT / rel).resolve()
                if not dest.is_relative_to(ROOT / "data") or str(dest).casefold() in seen:
                    raise ValueError(f"Unsafe or duplicate data_dir for {i.id}")
                seen.add(str(dest).casefold())
                folders[i.id] = dest
            out[i.id]=i
    return out, folders



def catalog(path):
    return load_catalog(path)[0]


def directory(folders, instrument_id):
    if instrument_id not in folders:
        raise ValueError(f"Missing data_dir for {instrument_id}. Update the catalog or use an explicit path.")
    return folders[instrument_id]


def datasets(item, instruments, folders, year=None):
    """Expand a catalog ID or a legacy path into individual input files."""
    key = str(item)
    if key in instruments:
        folder = directory(folders, key)
        files = [p for p in folder.glob("*_M1_*.csv") if p.name.startswith(key+"_M1_")]
        if (folder/"m1.csv").is_file():
            files.append(folder/"m1.csv")
    else:
        folder = Path(item)
        files = list(folder.glob("*_M1_*.csv")) if folder.is_dir() else [folder]
    if year is not None:
        files = [p for p in files if f"_M1_{year}-" in p.name]
    if not files:
        raise ValueError(f"No matching M1 CSV files in {folder}")
    return sorted(files)
