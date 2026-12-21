
#!/usr/bin/env python

from os import listdir
import re
import json
import time
import numpy as np
import os
import subprocess
from pathlib import Path
import argparse
from datetime import datetime, timedelta
import logging
from logging.handlers import RotatingFileHandler
import signal
import sys
import shutil

from rw import gw_handler
from instruments import RFSoC


LOGGER_NAME = "acquisition"
LOG_FILE = "aquisition.log"
shutdown_requested = False


def setup_logger(verbose=1):
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger

    level = logging.WARNING if verbose == 0 else logging.DEBUG if verbose >= 2 else logging.INFO
    logger.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(fmt)

    logfile = RotatingFileHandler(LOG_FILE, maxBytes=50 * 1024 * 1024, backupCount=5)
    logfile.setLevel(logging.DEBUG)
    logfile.setFormatter(fmt)

    logger.addHandler(console)
    logger.addHandler(logfile)
    logger.propagate = False
    return logger


logger = logging.getLogger(LOGGER_NAME)


def log(message='', level=1):
    if level >= 5:
        logger.debug(message)
    elif level >= 2:
        logger.info("  " + message)
    else:
        logger.info(message)


def make_gw_name(daily=False, timestamp=None, recovery=False):
    timestamp = timestamp or datetime.now()
    name = timestamp.strftime("%d%m%y" if daily else "%d%m%y_%H%M")
    return name + ("_new" if recovery else "")


def h5repack_file(filepath, extra_opts=""):
    filepath = os.path.abspath(filepath)
    if not os.path.exists(filepath):
        logger.warning("h5repack skipped: file not found: %s", filepath)
        return False

    tmp_path = filepath + ".repack_tmp"
    cmd = ["h5repack"] + extra_opts.split() + [filepath, tmp_path]
    logger.info("Running h5repack on %s", filepath)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            logger.error("h5repack failed (%d): %s", result.returncode, result.stderr.strip())
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            return False
        os.replace(tmp_path, filepath)
        logger.info("h5repack done: %s", filepath)
        return True
    except FileNotFoundError:
        logger.error("h5repack executable not found")
    except Exception:
        logger.exception("h5repack error on %s", filepath)

    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except Exception:
            logger.exception("Could not remove temporary file %s", tmp_path)
    return False


def write_gw_data(raw_data_folder="received_data", data_key="arr_0",
                  delete=True, writer=None, tentac_folder_name="for_tentacular",
                  save_tentacular=True):
    lista = np.array(listdir(raw_data_folder))
    lista_to_del = []

    for el in lista:
        if "config" not in el:
            continue

        numbers = re.findall(r'\d+', el)
        if not numbers:
            logger.warning("Cannot extract number from %s", el)
            continue

        number = numbers[0]
        config_path = os.path.join(raw_data_folder, el)

        try:
            with open(config_path) as f:
                dic = json.load(f)
            idata_path = os.path.join(raw_data_folder, "ivals_" + number + ".npz")
            qdata_path = os.path.join(raw_data_folder, "qvals_" + number + ".npz")
            idata = np.load(idata_path)
            qdata = np.load(qdata_path)
        except Exception:
            logger.exception("Could not load data for configuration %s", number)
            continue

        try:
            for i, key in enumerate(dic.keys()):
                dic[key]["i"] = idata[data_key][i].astype("int32")
                dic[key]["q"] = qdata[data_key][i].astype("int32")
                writer.write_data(resonance_label=key, dictionary=dic[key])
        except Exception:
            logger.exception("Could not write configuration %s to GW file", number)
            continue

        lista_to_del += [el, "ivals_" + number + ".npz", "qvals_" + number + ".npz"]

    if save_tentacular:
        Path(tentac_folder_name).mkdir(parents=True, exist_ok=True)

        copied = []
        for el in lista_to_del:
            src = os.path.join(raw_data_folder, el)
            dst = os.path.join(tentac_folder_name, el)
            try:
                result = subprocess.run(["cp", src, dst], capture_output=True, text=True, check=False)
                if result.returncode != 0:
                    logger.error("cp failed for %s -> %s: %s", src, dst, result.stderr.strip())
                    continue
                copied.append(el)
            except Exception:
                logger.exception("Error copying %s", src)

        for el in copied:
            src = os.path.join(raw_data_folder, el)
            try:
                if delete:
                    os.remove(src)
                else:
                    processed_folder = os.path.join(raw_data_folder, "processed_data")
                    Path(processed_folder).mkdir(parents=True, exist_ok=True)
                    shutil.move(src, os.path.join(processed_folder, el))
            except Exception:
                logger.exception("Could not finalize processed file %s", src)
    else:
        logger.debug("Skipping for_tentacular copy (--tentacular=0)")
        for el in lista_to_del:
            src = os.path.join(raw_data_folder, el)
            try:
                if delete:
                    os.remove(src)
                else:
                    processed_folder = os.path.join(raw_data_folder, "processed_data")
                    Path(processed_folder).mkdir(parents=True, exist_ok=True)
                    shutil.move(src, os.path.join(processed_folder, el))
            except Exception:
                logger.exception("Could not finalize processed file %s", src)

def safe_merge_and_compress(writer, name):
    try:
        writer.merge_and_compress()
        logger.info("Compressed %s", name)
        return True
    except Exception:
        logger.exception("merge_and_compress failed for %s; continuing", name)
        return False


def signal_handler(signum, frame):
    global shutdown_requested
    shutdown_requested = True
    try:
        name = signal.Signals(signum).name
    except Exception:
        name = str(signum)
    logger.warning("%s received; stopping downloader. RFSoC acquisition will NOT be stopped.", name)


def main():
    usage = '\n acquisition.py -p /path/for/the/output/file -t 1 -cf /path/for/the/csv/file\n'
    usage += '    Start a new acquisition using the configuration provided in the CSV file\n\n'
    usage += 'acquisition.py -p /path/for/the/output/file -t 1 -fc 5e6 -fs 100 -Nm 16\n'
    usage += '    Start a new acquisition by configuring 16 lock-ins at different frequencies centered at 5 MHz\n\n'
    usage += 'acquisition.py -p /path/for/the/output/file -t 1 -fm 4e6 -fs 100 -Nm 16\n'
    usage += '    Start a new acquisition starting from 4 MHz\n\n'
    usage += 'acquisition.py -p /path/for/the/output/file -t 1 -fM 7e6 -fs 100 -Nm 16\n'
    usage += '    Start a new acquisition ending at 7 MHz\n\n'
    usage += '-------------------------------------------------------------\n'
    usage += '-t 1 --> start new acquisition. Stop existing acquisition.\n'
    usage += '-t 0 --> Continue existing acquisition. Ignore other input options\n'
    usage += '-t 2 --> Stop existing acquisition. Ignore other input options\n'
    usage += '-------------------------------------------------------------\n'

    parser = argparse.ArgumentParser(
        description='Config and download data from the RfSoc',
        usage=usage
    )
    parser.add_argument("--tentacular", dest="tentacular", type=int, default=0,
                    help="1 = copy data to for_tentacular, 0 = skip  (default)")
    parser.add_argument("-p", "--output_path", dest="output_path", type=str, default=".")
    parser.add_argument("-b", "--buffer", dest="buffer", type=int, default=20)
    parser.add_argument("-s", "--sleep", dest="sleep", type=float, default=10)
    parser.add_argument("-del", "--delete", dest="delete", type=int, default=1)
    parser.add_argument("-t", "--type", dest="type", type=int, required=True)
    parser.add_argument("-ho", "--host", dest="host", type=str, default="212.189.204.163")
    parser.add_argument("-v", "--verbose", dest="verbose", type=int, default=1)
    parser.add_argument("-cf", "--csv", dest="csv", type=str, default=None)
    parser.add_argument("-r", "--rotate_minutes", dest="rotate_minutes", type=float, default=1440)
    parser.add_argument("-rp", "--repack", dest="repack", type=int, default=0)
    parser.add_argument("-rpo", "--repack_opts", dest="repack_opts", type=str, default="")
    parser.add_argument(
        "--recovery",
        action="store_true",
        help="continue an existing RFSoC acquisition and use '_new' GW filename"
    )

    args = parser.parse_args()

    if args.rotate_minutes <= 0:
        parser.error("--rotate_minutes must be > 0")

    global logger
    logger = setup_logger(args.verbose)

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    now = datetime.now()
    daily = args.rotate_minutes == 1440
    current_fname = make_gw_name(daily, now, args.recovery)
    rotation_start = now
    current_date = now.date()

    writer = None
    xilinx = None

    logger.info("------------------------------------------------------------")
    logger.info("acquisition started | PID=%d | host=%s", os.getpid(), args.host)
    logger.info("GW file: %s", os.path.join(args.output_path, current_fname + ".gw"))
    logger.info("Sleep: %s s | Buffer: %s", args.sleep, args.buffer)

    if args.recovery:
        logger.warning("RECOVERY MODE: RFSoC acquisition will NOT be modified")
        logger.warning("Using recovery GW file: %s.gw", current_fname)

    try:
        xilinx = RFSoC.LoRFSoC(args.host)
        output = xilinx.get_status()

        if output is None:
            logger.error("Could not get RFSoC status")
            return

        logger.info("RFSoC status: %s", output)

        input_dic = None
        obj = None

        if not args.recovery and args.csv is not None:
            input_dic = xilinx.load_csv(args.csv)
            if input_dic is not None:
                logger.info("Configuration loaded from %s", args.csv)
                obj = 1

        output = xilinx.get_status()

        if output == "idle":
            if args.recovery:
                logger.error("Recovery requested but RFSoC is idle; no acquisition to recover")
                return

            if args.type == 2:
                logger.info("No existing acquisition is present")
                return

            logger.info("Starting new acquisition...")
            if obj is not None:
                xilinx.send_config_file(input_dic)
            xilinx.start_acquisition()
            logger.info("Acquisition started")

        elif output == "running":
            if args.recovery:
                logger.info("Recovery: existing acquisition detected; leaving it untouched")

            elif args.type == 1:
                logger.info("Existing acquisition found; stopping and starting a new one")
                xilinx.stop_acquisition()
                if obj is not None:
                    xilinx.send_config_file(input_dic)
                xilinx.clear_files()
                xilinx.start_acquisition()
                logger.info("New acquisition started")

            elif args.type == 2:
                logger.info("Stopping existing acquisition")
                xilinx.stop_acquisition()
                xilinx.clear_files()
                return

            else:
                logger.info("Continuing existing acquisition")

        else:
            logger.error("Unknown RFSoC status: %r", output)
            return

        writer = gw_handler.GwWriter(
            output_path=args.output_path,
            name=current_fname
        )

        logger.info("Writer ready: %s", os.path.join(args.output_path, current_fname + ".gw"))

        while not shutdown_requested:
            time.sleep(args.sleep)
            now = datetime.now()

            if daily:
                rotate = now.date() != current_date
            else:
                rotate = now - rotation_start >= timedelta(minutes=args.rotate_minutes)

            if rotate:
                logger.info("Rotation reached; closing %s", current_fname)

                safe_merge_and_compress(writer, current_fname)

                if args.repack:
                    gw_path = os.path.join(args.output_path, current_fname + ".gw")
                    h5repack_file(gw_path, args.repack_opts)

                del writer

                if daily:
                    current_date = now.date()
                    current_fname = make_gw_name(True, now, args.recovery)
                else:
                    current_fname = make_gw_name(False, now, args.recovery)
                    rotation_start = now

                writer = gw_handler.GwWriter(
                    output_path=args.output_path,
                    name=current_fname
                )

                logger.info("New file started: %s",
                            os.path.join(args.output_path, current_fname + ".gw"))

            file_in_folder = listdir("/bauscia-nas/data/rfsoc_savedir")
            if len(file_in_folder) <= 2:
                continue

            try:
                write_gw_data(
                    raw_data_folder="/bauscia-nas/data/rfsoc_savedir",
                    delete=bool(args.delete),
                    writer=writer,
                    tentac_folder_name="/bauscia-nas/data/for_tentacular",
                    save_tentacular=bool(args.tentacular)   # <-- aggiunto
                )
            except Exception:
                logger.exception("Unexpected error in write_gw_data(); continuing")

            try:
                reader = gw_handler.GwReader(
                    os.path.join(args.output_path, current_fname + ".gw")
                )

                regroup = False
                for tone in reader.get_tones_labels():
                    tstart, tstop = reader.get_times(Tname=tone, epoch=False)
                    buffer = len(reader.get_tones_loc(tone))
                    logger.info("%s | buffer=%d | tstart=%s | tstop=%s",
                                tone, buffer, tstart, tstop)

                    if buffer >= args.buffer:
                        regroup = True

                if regroup:
                    safe_merge_and_compress(writer, current_fname)

            except Exception:
                logger.exception("Error while inspecting GW buffer; continuing")

    except KeyboardInterrupt:
        logger.warning("KeyboardInterrupt: downloader stopped; RFSoC acquisition remains active")

    except Exception:
        logger.exception("============================================================")
        logger.critical("acquisition PROCESS CRASHED")
        logger.critical("RFSoC acquisition was NOT stopped")
        logger.critical("A watchdog can restart acquisition in recovery mode")
        raise

    finally:
        if writer is not None:
            safe_merge_and_compress(writer, current_fname)
        logger.info("acquisition stopped; RFSoC acquisition was NOT stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            logger.critical("acquisition exited with an unhandled exception; RFSoC remains active")
        except Exception:
            pass
        sys.exit(1)
