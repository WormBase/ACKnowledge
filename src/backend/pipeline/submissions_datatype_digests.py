#!/usr/bin/env python3

import argparse
import logging
import json

from wbtools.db.dbmanager import WBDBManager

from src.backend.common.config import load_config_from_file
from src.backend.common.emailtools import EmailManager

AFP_WATCHERS_TABLES = {
       "hinxton@wormbase.org": ["afp_structcorr", "afp_seqchange", "afp_othervariation", "afp_strain",
                                "afp_otherstrain", "afp_rnaseq"],
       "karen@wormbase.org": ["afp_othertransgene", "afp_overexpr"],
       "daniela@wormbase.org": ["afp_otherantibody", "afp_antibody", "afp_otherexpr", "afp_comment"],
       "raymond@caltech.edu": ["afp_siteaction", "afp_timeaction"],
       "jae.cho@wormbase.org": ["afp_geneprod"],
       "garys@caltech.edu": ["afp_newmutant", "afp_rnai", "afp_chemphen", "afp_envpheno"],
       "vanauken@caltech.edu": ["afp_catalyticact", "afp_comment", "afp_otherspecies"],
       "ranjana@caltech.edu": ["afp_humdis"]
   }

# AFP_WATCHERS_TABLES = {
#      "valearna@caltech.edu": ["afp_otherspecies"],
#  }

logger = logging.getLogger(__name__)


def _disease_name(disease):
    if isinstance(disease, dict):
        return (disease.get("name") or "").strip()
    if isinstance(disease, str):
        return disease.strip()
    return ""


def filter_and_format_disease_submissions(papers_val):
    """Filter and reformat afp_humdis submissions for the curator digest.

    For each (paper_id, raw_value):
      - JSON dict with checked=false -> dropped.
      - JSON dict with checked=true  -> display string built from the
        'comment' field and the entries in 'diseases'. The submission form
        stores each entry as its label string ("Parkinson's disease
        ( DOID:14330 ) "); an entry that is a dict contributes its 'name'.
        Falls back to "Checked" when both are empty.
      - Anything else (legacy non-JSON, JSON that isn't a dict) -> kept
        with its original value so pre-JSON submissions still surface.
    """
    out = {}
    for pap_id, val in papers_val.items():
        try:
            data = json.loads(val)
        except (json.JSONDecodeError, TypeError):
            out[pap_id] = val
            continue
        if not isinstance(data, dict):
            out[pap_id] = val
            continue
        if not data.get("checked", False):
            continue
        comment = (data.get("comment") or "").strip()
        names = [_disease_name(d) for d in data.get("diseases") or []]
        names = [name for name in names if name]
        parts = []
        if comment:
            parts.append(comment)
        if names:
            parts.append("diseases: " + ", ".join(names))
        out[pap_id] = "; ".join(parts) if parts else "Checked"
    return out


def main():
    parser = argparse.ArgumentParser(description="Send digest to curators for data submitted through the AFP")
    parser.add_argument("-N", "--db-name", metavar="db_name", dest="db_name", type=str)
    parser.add_argument("-U", "--db-user", metavar="db_user", dest="db_user", type=str)
    parser.add_argument("-P", "--db-password", metavar="db_password", dest="db_password", type=str)
    parser.add_argument("-H", "--db-host", metavar="db_host", dest="db_host", type=str)
    parser.add_argument("-p", "--email-password", metavar="email_passwd", dest="email_passwd", type=str)
    parser.add_argument("-S", "--email-user", metavar="email_user", dest="email_user", type=str)
    parser.add_argument("-w", "--tazendra-username", metavar="tazendra_user", dest="tazendra_user", type=str)
    parser.add_argument("-z", "--tazendra-password", metavar="tazendra_password", dest="tazendra_password", type=str)
    parser.add_argument("-l", "--log-file", metavar="log_file", dest="log_file", type=str, default=None,
                        help="path to the log file to generate. Default ./afp_pipeline.log")
    parser.add_argument("-L", "--log-level", dest="log_level", choices=['DEBUG', 'INFO', 'WARNING', 'ERROR',
                                                                        'CRITICAL'], default="INFO",
                        help="set the logging level")

    args = parser.parse_args()
    logging.basicConfig(filename=args.log_file, level=args.log_level,
                        format='%(asctime)s - %(name)s - %(levelname)s:%(message)s')

    db_manager = WBDBManager(dbname=args.db_name, user=args.db_user, password=args.db_password, host=args.db_host)
    config = load_config_from_file()
    email_manager = EmailManager(config=config, email_passwd=args.email_passwd, email_user=args.email_user)
    with db_manager, email_manager:
        for afp_watcher, tables_to_watch in AFP_WATCHERS_TABLES.items():
            for table_to_watch in tables_to_watch:
                positive_papers_val = db_manager.afp.get_positive_paper_ids_sumbitted_last_month_for_data_type(
                    table_to_watch, tazendra_user=args.tazendra_user, tazendra_password=args.tazendra_password)
                if table_to_watch == "afp_humdis":
                    positive_papers_val = filter_and_format_disease_submissions(positive_papers_val)
                if len(positive_papers_val) > 0:
                    if table_to_watch == "afp_othertransgene" or table_to_watch == "afp_otherantibody" or table_to_watch == "afp_otherspecies":
                        positive_papers_val = {pap_id: ", ".join([tr_data["name"] for tr_data in json.loads(val)]) for
                                               pap_id, val in positive_papers_val.items()}
                    email_manager.send_new_data_notification_email_to_watcher(table_to_watch, positive_papers_val,
                                                                              [afp_watcher])
    logger.info("Pipeline finished successfully")


if __name__ == '__main__':
    main()
