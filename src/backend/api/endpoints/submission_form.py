import logging
import os
import json

import falcon
import urllib.parse

from typing import List
from urllib.request import urlopen

from wbtools.db.dbmanager import WBDBManager
from wbtools.literature.paper import ABCRequestError

from src.backend.api.endpoints.ack_form_abc import sync_paper_to_abc
from src.backend.common.abc_autocomplete import SEARCHES as ABC_AUTOCOMPLETE_TYPES, autocomplete_lines, species_taxa
from src.backend.common.abc_paper_data import (WB_PAPER_ID, AbcUnavailableError, ack_pipeline_levels,
                                               ack_pipeline_tfp_strings, get_ack_form_afp_values,
                                               get_ack_pipeline_tags)
from src.backend.common.config import load_config_from_file
from src.backend.common.emailtools import EmailManager, to_redirect_url
from src.backend.common.species_taxa import names_without_ids, split_form_species, with_taxon_ids
from src.backend.common.google_drive_service import GoogleDriveService

logger = logging.getLogger(__name__)

MANUAL_ONLY_DATATYPES = ("seqchange",)
# namespace of the per-paper advisory lock that serialises saves of one paper (SCRUM-4141)
SAVE_LOCK_NAMESPACE = 4141


class PaperInfoReader:

    def __init__(self):
        self.base_url = os.getenv("PAPER_INFO_API", "https://caltech-curation.textpressolab.com/pub/cgi-bin/forms/textpresso/first_pass_api.cgi?action=jsonPaper")
        self.datatype_topics = load_config_from_file()["abc_classifications"]["datatype_topics"]

    def on_get(self, req, resp):
        paper_id = req.params["paper"]
        paper_passwd = req.get_param("passwd")
        if not paper_id or not paper_passwd:
            raise falcon.HTTPBadRequest("Missing parameters", "Both 'paper' and 'passwd' parameters are required.")
        if not WB_PAPER_ID.fullmatch(paper_id):
            raise falcon.HTTPBadRequest("Invalid parameter", "'paper' must be a WB paper number.")

        url = f"{self.base_url}&paper={paper_id}&passwd={paper_passwd}"
        try:
            data = urlopen(url)
            body = data.read().decode('utf-8')
        except Exception as e:
            logger.error(f"Error fetching paper data: {e}")
            raise falcon.HTTPInternalServerError("Error fetching paper data")
        try:
            resp.body = self.add_ack_pipeline_data(paper_id, body)
        except AbcUnavailableError as e:
            logger.error(f"Error fetching the saved answers of paper {paper_id}: {e}")
            raise falcon.HTTPInternalServerError("Error fetching paper data")
        resp.status = falcon.HTTP_200

    def add_ack_pipeline_data(self, paper_id, body):
        """Replace the Caltech pre-checks and pre-populated entities in the CGI JSON with the paper's
        ACKnowledge_pipeline tags in the ABC, each where the paper has them (SCRUM-6593).

        seqchange is manual-only: its automated value is always removed.

        The saved author answers (afp) of the sections the ABC holds are replaced with those rebuilt from the
        paper's ACKnowledge_form tags (SCRUM-4141); a section without tags is unanswered (null). Raises
        AbcUnavailableError when they can't be read: Caltech's copy is never shown instead.
        """
        try:
            data = json.loads(body)
        except ValueError:
            logger.warning(f"Paper info of {paper_id} is not JSON, returning it unchanged")
            return body
        if not isinstance(data, dict):
            return body
        for datatype in MANUAL_ONLY_DATATYPES:
            self._field(data, datatype).pop("blackbox", None)
        for table, value in get_ack_form_afp_values(paper_id, species_ids=True).items():
            self._field(data, table[len("afp_"):])["afp"] = value
        tags = get_ack_pipeline_tags(paper_id)
        if tags is None:
            self._add_species_ids(data)
            return json.dumps(data)
        levels = ack_pipeline_levels(tags, self.datatype_topics)
        if levels:
            for datatype in self.datatype_topics:
                field = self._field(data, datatype)
                # a Caltech value must not pre-check a datatype ACKnowledge didn't pre-check
                field.pop("blackbox", None)
                if datatype in levels:
                    field["blackbox"] = levels[datatype]
        tfp_strings = ack_pipeline_tfp_strings(tags, species_ids=True)
        if tfp_strings is not None:
            for table, value in tfp_strings.items():
                self._field(data, table)["tfp"] = value
        self._add_species_ids(data)
        return json.dumps(data)

    @staticmethod
    def _add_species_ids(data):
        """give a taxon id to the species still listed by name only (Caltech's pre-populated species, for papers
        without ACKnowledge_pipeline tags), from an exact name match in the A-team (SCRUM-7039); without the ABC the
        names stay as they are and the save resolves them"""
        species = data.get("species")
        if not isinstance(species, dict):
            return
        names = [name for key in ("afp", "tfp") if isinstance(species.get(key), str)
                 for name in names_without_ids(species[key])]
        if not names:
            return
        try:
            taxa = species_taxa(names)
        except ABCRequestError as e:
            logger.warning(f"Species names left without taxon ids: {e}")
            return
        for key in ("afp", "tfp"):
            if isinstance(species.get(key), str):
                species[key] = with_taxon_ids(species[key], taxa)

    @staticmethod
    def _field(data, key):
        if not isinstance(data.get(key), dict):
            data[key] = {}
        return data[key]


class AutocompleteReader:
    """the form's autocompletes: from the A-team through the ABC, persons from the caltech-curation CGI (SCRUM-7039)"""

    def __init__(self):
        self.base_url = os.getenv("AUTOCOMPLETE_API", "https://caltech-curation.textpressolab.com/pub/cgi-bin/forms/datatype_objects.cgi?action=autocompleteXHR")

    def on_get(self, req, resp):
        search_type = req.get_param("objectType")
        entity = req.get_param("userValue")
        if not search_type or not entity:
            raise falcon.HTTPBadRequest("Missing parameters", "Both 'objectType' and 'userValue' parameters are required.")
        resp.body = autocomplete(search_type, entity, self.base_url)
        resp.status = falcon.HTTP_200


class DiseaseAutocompleteReader:

    def __init__(self):
        self.base_url = os.getenv("AUTOCOMPLETE_API", "https://caltech-curation.textpressolab.com/pub/cgi-bin/forms/datatype_objects.cgi?action=autocompleteXHR")

    def on_get(self, req, resp):
        search_term = req.get_param("userValue")
        if not search_term:
            raise falcon.HTTPBadRequest("Missing parameter", "'userValue' parameter is required.")
        resp.body = autocomplete("humandoid", search_term, self.base_url)
        resp.status = falcon.HTTP_200


def autocomplete(search_type: str, entity: str, cgi_url: str) -> str:
    """the autocomplete text lines of one search: from the ABC for the types it serves, else from the CGI"""
    try:
        if search_type in ABC_AUTOCOMPLETE_TYPES:
            return autocomplete_lines(search_type, entity)
        data = urlopen(f"{cgi_url}&objectType={urllib.parse.quote(search_type)}&userValue={urllib.parse.quote(entity)}")
        return data.read().decode('utf-8')
    except Exception as e:
        logger.error(f"Error fetching {search_type} autocomplete data: {e}")
        raise falcon.HTTPInternalServerError("Error fetching autocomplete data")


class FeedbackFormReader:

    def __init__(self, db_manager: WBDBManager, admin_emails: List[str], email_passwd: str):
        self.db = db_manager
        self.admin_emails = admin_emails
        self.email_passwd = email_passwd

    def on_post(self, req, resp):
        with self.db:
            paper_id = self.db.afp.get_paper_id_from_passwd(req.media["passwd"]) if "passwd" in req.media else None
            if paper_id:
                logger.info(f"Paper found: {paper_id}")

                person_id = self.db.afp.get_latest_contributor_id(paper_id=paper_id)
                if person_id:
                    person_id = person_id.replace('two', '')
                else:
                    person_id = req.media.get("person_id")

                if person_id:
                    fullname = self.db.person.get_fullname_from_personid(person_id="two" + person_id)
                    if fullname and fullname != "Unknown user":
                        logger.info(f"User identified: {fullname} (WBPerson{person_id}) for paper {paper_id}")
                        resp.body = json.dumps({"fullname": fullname, "person_id": person_id})
                    else:
                        logger.warning(
                            f"User not found for person_id WBPerson{person_id}, paper {paper_id}"
                        )
                        resp.body = json.dumps({"fullname": None, "person_id": None,
                                                "error": "user_not_found"})
                else:
                    logger.warning(f"No person_id provided or found for paper {paper_id}")
                    resp.body = json.dumps({"fullname": None, "person_id": None,
                                            "error": "user_not_found"})
                resp.status = falcon.HTTP_200
            else:
                raise falcon.HTTPError(falcon.HTTP_401)


class FeedbackFormWriter:

    def __init__(self, db_manager: WBDBManager, admin_emails: List[str], email_passwd: str,
                 email_user: str, afp_base_url: str, test):
        self.db = db_manager
        self.logger = logging.getLogger("AFP API")
        self.admin_emails = admin_emails
        self.afp_base_url = afp_base_url
        config = load_config_from_file()
        self.email_manager = EmailManager(config=config, email_passwd=email_passwd, email_user=email_user)
        self.test = test

    def on_post(self, req, resp):
        """Save the answers to Caltech and, as ACKnowledge_form tags, to the ABC: both or neither (SCRUM-4141).

        The Caltech writes stay uncommitted until the ABC accepted the save's batch; an ABC failure rolls them
        back and the form shows an error. The final-submit emails are sent only after both are saved.
        """
        paper_id = self.db.afp.get_paper_id_from_passwd(req.media["passwd"]) if "passwd" in req.media else None
        if not paper_id:
            raise falcon.HTTPError(falcon.HTTP_401)
        if "comments" in req.media and not req.media.get("person_id", ""):
            self.logger.error(f"Submission attempted without person_id for paper {paper_id}")
            raise falcon.HTTPBadRequest(
                title="Missing person_id",
                description="A valid user identity is required to submit."
            )
        submission = None
        abc_written = False
        # the form sends each species with its taxon; Caltech stores the names, the ABC sync gets the taxa (SCRUM-7039)
        form_taxa = {}
        if isinstance(req.media.get("species_list"), str):
            req.media["species_list"], form_taxa = split_form_species(req.media["species_list"])
        try:
            with self.db.transaction():
                self.logger.info("paper found")
                # one save of a paper at a time ("save all" posts every widget at once): the next one waits, then
                # sees this one's answers in Caltech and its tags in the ABC, so it compares with the real state
                self.db.afp.curs.execute("SELECT pg_advisory_xact_lock(%s, %s)",
                                         (SAVE_LOCK_NAMESPACE, int(paper_id)))
                self._write_answers(paper_id, req.media)
                if "comments" in req.media:
                    submission = self._write_final_submission(paper_id, req.media)
                abc_written = sync_paper_to_abc(self.db, paper_id, req.media, form_taxa)
        except Exception as e:
            if abc_written:
                self.logger.error(f"ABC ahead of Caltech for paper {paper_id}: the ABC batch was applied but the "
                                  f"Caltech commit failed: {e}")
            else:
                self.logger.error(f"Save failed for paper {paper_id}, nothing was saved: {e}")
            raise falcon.HTTPInternalServerError(
                title="Save failed",
                description="Your answers could not be saved. Please try again later.")
        if submission is not None:
            self._send_submission_emails(submission)
        resp.body = '{"result": "success"}'
        resp.status = falcon.HTTP_200

    def _write_answers(self, paper_id, media):
        """the afp_* writes of the answers in the request, as before SCRUM-4141 (not committed here)"""
        # overview
        if "gene_list" in media:
            self.db.afp.set_gene_list(genes=media["gene_list"], paper_id=paper_id)
            if self.db.afp.author_has_submitted(paper_id=paper_id):
                person_id = media.get("person_id", "")
                self.db.afp.set_pap_gene_list(paper_id=paper_id, person_id=person_id)
                self.db.afp.set_contributor(paper_id=paper_id, person_id=person_id)
                self.db.afp.set_last_touched(paper_id=paper_id)

        if "gene_model_update" in media:
            self.db.afp.set_gene_model_update(gene_model_update=media["gene_model_update"],
                                              paper_id=paper_id)
        if "species_list" in media:
            self.db.afp.set_submitted_species_list(species=media["species_list"], paper_id=paper_id)
            if self.db.afp.author_has_submitted(paper_id=paper_id):
                person_id = media.get("person_id", "")
                self.db.afp.set_pap_species_list(paper_id=paper_id, person_id=person_id)
                self.db.afp.set_contributor(paper_id=paper_id, person_id=person_id)
                self.db.afp.set_last_touched(paper_id=paper_id)

        if "other_species" in media:
            self.db.afp.set_submitted_other_species(other_species=media["other_species"], paper_id=paper_id)

        # genetics
        if "alleles_list" in media:
            self.db.afp.set_submitted_alleles_list(alleles=media["alleles_list"], paper_id=paper_id)
        if "allele_seq_change" in media:
            self.db.afp.set_submitted_allele_seq_change(allele_seq_change=media["allele_seq_change"],
                                                        paper_id=paper_id)
        if "other_alleles" in media:
            self.db.afp.set_submitted_other_alleles(other_alleles=media["other_alleles"], paper_id=paper_id)
        if "strains_list" in media:
            self.db.afp.set_submitted_strains_list(strains=media["strains_list"], paper_id=paper_id)
        if "other_strains" in media:
            self.db.afp.set_submitted_other_strains(other_strains=media["other_strains"], paper_id=paper_id)

        # reagent
        if "transgenes_list" in media:
            self.db.afp.set_submitted_transgenes_list(transgenes=media["transgenes_list"],
                                                      paper_id=paper_id)
        if "new_transgenes" in media:
            self.db.afp.set_submitted_new_transgenes(new_transgenes=media["new_transgenes"],
                                                     paper_id=paper_id)
        if "new_antibody" in media:
            self.db.afp.set_submitted_new_antibody(new_antibody=media["new_antibody"], paper_id=paper_id)
        if "other_antibodies" in media:
            self.db.afp.set_submitted_other_antibodies(other_antibodies=media["other_antibodies"],
                                                       paper_id=paper_id)

        # expression
        if "anatomic_expr" in media:
            self.db.afp.set_submitted_anatomic_expr(anatomic_expr=media["anatomic_expr"], paper_id=paper_id)
        if "site_action" in media:
            self.db.afp.set_submitted_site_action(site_action=media["site_action"], paper_id=paper_id)
        if "time_action" in media:
            self.db.afp.set_submitted_time_action(time_action=media["time_action"], paper_id=paper_id)
        # interactions
        if "gene_int" in media:
            self.db.afp.set_submitted_gene_int(gene_int=media["gene_int"], paper_id=paper_id)
        if "phys_int" in media:
            self.db.afp.set_submitted_phys_int(phys_int=media["phys_int"], paper_id=paper_id)
        if "gene_reg" in media:
            self.db.afp.set_submitted_gene_reg(gene_reg=media["gene_reg"], paper_id=paper_id)

        # phenotypes
        if "allele_pheno" in media:
            self.db.afp.set_submitted_allele_pheno(allele_pheno=media["allele_pheno"], paper_id=paper_id)
        if "rnai_pheno" in media:
            self.db.afp.set_submitted_rnai_pheno(rnai_pheno=media["rnai_pheno"], paper_id=paper_id)
        if "transover_pheno" in media:
            self.db.afp.set_submitted_transover_pheno(transover_pheno=media["transover_pheno"],
                                                      paper_id=paper_id)
        if "chemical" in media:
            self.db.afp.set_submitted_chemical(chemical=media["chemical"], paper_id=paper_id)
        if "env" in media:
            self.db.afp.set_submitted_env(env=media["env"], paper_id=paper_id)
        if "protein" in media:
            self.db.afp.set_submitted_protein(protein=media["protein"], paper_id=paper_id)
        if "othergenefunc" in media:
            self.db.afp.set_submitted_othergenefunc(othergenefunc=media["othergenefunc"], paper_id=paper_id)

        # disease
        if "disease" in media:
            # Create structured JSON for disease data
            disease_value = media["disease"]
            comment = disease_value if disease_value != "Checked" and disease_value != "" else ""
            diseases = media.get("disease_list", []) if isinstance(media.get("disease_list"), list) else []
            disease_data = {
                "checked": disease_value != "" and disease_value != "Checked",
                "comment": comment,
                "diseases": diseases
            }
            self.db.afp.set_submitted_disease(disease=json.dumps(disease_data), paper_id=paper_id)

    def _write_final_submission(self, paper_id, media) -> dict:
        """the final-submit Caltech writes, and what the emails sent after the commit need"""
        person_id = media.get("person_id", "")
        self.db.afp.set_submitted_comments(comments=media["comments"], paper_id=paper_id)
        self.db.afp.set_pap_gene_list(paper_id=paper_id, person_id=person_id)
        self.db.afp.set_pap_species_list(paper_id=paper_id, person_id=person_id)
        self.db.afp.set_contributor(paper_id=paper_id, person_id=person_id)
        self.db.afp.set_version(paper_id=paper_id)
        self.db.afp.set_last_touched(paper_id=paper_id)
        paper_title = self.db.paper.get_paper_title(paper_id)
        paper_journal = self.db.paper.get_paper_journal(paper_id)
        author_email = self.db.person.get_email(person_id)
        doi = self.db.paper.get_doi(paper_id)
        doi = doi if doi else ""
        url = self.afp_base_url + "?paper=" + paper_id + "&passwd=" + media["passwd"] + "&title=" + \
            urllib.parse.quote(paper_title) + "&journal=" + \
            urllib.parse.quote(paper_journal) + "&pmid=" + \
            self.db.paper.get_pmid(paper_id) + "&personid=" + \
            person_id[3:] + \
            "&hide_genes=false&hide_alleles=false&hide_strains=false&doi=" + \
            urllib.parse.quote(doi)
        # Get all author emails for the paper
        all_author_emails_result = self.db.afp.get_contact_emails(paper_id)
        if all_author_emails_result:
            # Check if result is already a list or a string
            if isinstance(all_author_emails_result, list):
                all_author_emails = [email.strip() for email in all_author_emails_result if email and email.strip()]
            else:
                # It's a string, split it
                all_author_emails = [email.strip() for email in all_author_emails_result.split(" | ")]
                # Remove any empty strings
                all_author_emails = [email for email in all_author_emails if email]
        else:
            # If no emails found in afp table, at least send to the current author
            all_author_emails = [author_email] if author_email else []
        # person_id from frontend already includes "two" prefix
        self.logger.info(f"Getting submitter name for person_id: {person_id}")
        submitter_name = self.db.person.get_fullname_from_personid(person_id)
        self.logger.info(f"Submitter name from DB: {submitter_name}")
        return {"paper_id": paper_id, "person_id": person_id, "paper_title": paper_title,
                "paper_journal": paper_journal, "author_email": author_email, "url": url,
                "all_author_emails": all_author_emails, "submitter_name": submitter_name}

    def _send_submission_emails(self, submission: dict):
        """the final-submit emails, sent once Caltech and the ABC both saved the submission"""
        paper_id = submission["paper_id"]
        person_id = submission["person_id"]
        paper_title = submission["paper_title"]
        author_email = submission["author_email"]
        url = submission["url"]
        form_url = to_redirect_url(self.afp_base_url, url)
        dashboard_url = "https://dashboard.acknowledge.textpressolab.com/paper?paper_id=" + paper_id
        self.logger.info(
            f"Submission received for paper {paper_id} by person_id {person_id}, "
            f"email: {author_email}, form_url: {url}, dashboard: {dashboard_url}"
        )
        self.email_manager.send_new_submission_notification_email_to_admin(paper_id, paper_title,
                                                                           submission["paper_journal"],
                                                                           author_email, self.admin_emails,
                                                                           dashboard_url, form_url, self.test)
        # Separate the submitting author from coauthors
        coauthor_emails = [email for email in submission["all_author_emails"] if email != author_email]
        submitter_name = submission["submitter_name"]
        # If name not found or is None/empty, use fallback
        if not submitter_name or submitter_name == "Unknown user" or submitter_name.strip() == "":
            self.logger.warning(f"Could not get submitter name for person_id {person_id}, using email as fallback")
            submitter_name = author_email or "Unknown author"

        # Send thank you email to the submitting author
        if author_email:
            self.email_manager.send_new_sub_thanks_email(
                paper_id=paper_id, paper_title=paper_title, test=self.test,
                recipients=([author_email] if not self.test else self.admin_emails))
        else:
            self.logger.warning(
                f"No email found for person_id {person_id}, skipping thank you email"
            )
            self.email_manager.send_user_error_notification(
                error_type="Missing Author Email",
                paper_id=paper_id,
                person_id=person_id,
                details="Author email is missing. Thank you email was not sent.",
                recipients=self.admin_emails,
                test=self.test
            )

        # Send notification email to coauthors (if any)
        if coauthor_emails and not self.test:
            self.email_manager.send_coauthor_notification_email(
                paper_id=paper_id, paper_title=paper_title, submitter_name=submitter_name,
                recipients=coauthor_emails, test=self.test)
        elif self.test and coauthor_emails:
            # In test mode, send to admin emails
            self.email_manager.send_coauthor_notification_email(
                paper_id=paper_id, paper_title=paper_title, submitter_name=submitter_name,
                recipients=self.admin_emails, test=self.test)


class AllelesSpreadsheetCreator:

    def __init__(self, db_manager: WBDBManager):
        self.db = db_manager
        self.logger = logging.getLogger("AFP API")
        try:
            self.google_drive_service = GoogleDriveService()
            # Validate credentials on startup
            if not self.google_drive_service.validate_credentials():
                self.logger.error("Google Drive credentials validation failed")
                self.google_drive_service = None
        except Exception as e:
            self.logger.error(f"Failed to initialize Google Drive service: {e}")
            self.google_drive_service = None

    def on_post(self, req, resp):
        if not self.google_drive_service:
            raise falcon.HTTPInternalServerError(
                title="Google Drive Service Unavailable",
                description="Google Drive integration is not properly configured"
            )

        # Validate required parameters
        if not req.media or 'passwd' not in req.media:
            raise falcon.HTTPBadRequest("Missing parameters", "Paper password is required")

        paper_id = self.db.afp.get_paper_id_from_passwd(req.media["passwd"])
        if not paper_id:
            raise falcon.HTTPError(falcon.HTTP_401, title="Unauthorized", description="Invalid paper password")

        with self.db:
            try:
                # Get paper information
                paper_title = self.db.paper.get_paper_title(paper_id) or "Unknown Title"
                pmid = self.db.paper.get_pmid(paper_id) or ""
                
                # Get author information
                person_id = req.media.get("person_id", "")
                # Use person_name from request if provided (preferred for logged-in user)
                author_name = req.media.get("person_name", "")
                
                # Fallback to database lookup if no name provided
                if not author_name and person_id:
                    fullname = self.db.person.get_fullname_from_personid("two" + person_id)
                    if fullname:
                        author_name = fullname
                    else:
                        # Fallback to email if name not found
                        author_email = self.db.person.get_email(person_id)
                        if author_email:
                            author_name = author_email
                
                # Final fallback
                if not author_name:
                    author_name = "Unknown Author"

                # Create folder and spreadsheet
                folder_id = self.google_drive_service.create_or_get_paper_folder(paper_id)
                spreadsheet_url = self.google_drive_service.create_alleles_spreadsheet(
                    folder_id, paper_id, paper_title, author_name, pmid
                )

                self.logger.info(f"Created alleles spreadsheet for paper {paper_id}")
                
                resp.body = json.dumps({
                    'spreadsheet_url': spreadsheet_url,
                    'paper_id': paper_id,
                    'success': True
                })
                resp.status = falcon.HTTP_200

            except Exception as e:
                self.logger.error(f"Error creating alleles spreadsheet for paper {paper_id}: {e}")
                raise falcon.HTTPInternalServerError(
                    title="Spreadsheet Creation Failed",
                    description="Failed to create Google Spreadsheet. Please try again later."
                )


class StrainsSpreadsheetCreator:
    """Endpoint to create strains spreadsheet in Google Drive."""
    
    def __init__(self, db_manager: WBDBManager):
        self.logger = logging.getLogger(__name__)
        self.db = db_manager
        self.google_drive_service = GoogleDriveService()
    
    def on_post(self, req, resp):
        """Create a strains spreadsheet for a paper."""
        if not self.google_drive_service.validate_credentials():
            raise falcon.HTTPServiceUnavailable(
                title="Service Unavailable",
                description="Google Drive integration is not properly configured"
            )

        # Validate required parameters
        if not req.media or 'passwd' not in req.media:
            raise falcon.HTTPBadRequest("Missing parameters", "Paper password is required")

        paper_id = self.db.afp.get_paper_id_from_passwd(req.media["passwd"])
        if not paper_id:
            raise falcon.HTTPError(falcon.HTTP_401, title="Unauthorized", description="Invalid paper password")

        with self.db:
            try:
                # Get paper information
                paper_title = self.db.paper.get_paper_title(paper_id) or "Unknown Title"
                pmid = self.db.paper.get_pmid(paper_id) or ""
                
                # Get author information
                person_id = req.media.get("person_id", "")
                # Use person_name from request if provided (preferred for logged-in user)
                author_name = req.media.get("person_name", "")
                
                # Fallback to database lookup if no name provided
                if not author_name and person_id:
                    fullname = self.db.person.get_fullname_from_personid("two" + person_id)
                    if fullname:
                        author_name = fullname
                    else:
                        # Fallback to email if name not found
                        author_email = self.db.person.get_email(person_id)
                        if author_email:
                            author_name = author_email
                
                # Final fallback
                if not author_name:
                    author_name = "Unknown Author"

                # Create folder and spreadsheet
                folder_id = self.google_drive_service.create_or_get_paper_folder(paper_id)
                spreadsheet_url = self.google_drive_service.create_strains_spreadsheet(
                    folder_id, paper_id, paper_title, author_name, pmid
                )

                self.logger.info(f"Created strains spreadsheet for paper {paper_id}")
                
                resp.body = json.dumps({
                    'spreadsheet_url': spreadsheet_url,
                    'paper_id': paper_id,
                    'success': True
                })
                resp.status = falcon.HTTP_200

            except Exception as e:
                self.logger.error(f"Error creating strains spreadsheet for paper {paper_id}: {e}")
                raise falcon.HTTPInternalServerError(
                    title="Spreadsheet Creation Failed",
                    description="Failed to create Google Spreadsheet. Please try again later."
                )


class TransgenesSpreadsheetCreator:
    """Endpoint to create transgenes spreadsheet in Google Drive."""

    def __init__(self, db_manager: WBDBManager):
        self.logger = logging.getLogger(__name__)
        self.db = db_manager
        try:
            self.google_drive_service = GoogleDriveService()
            # Validate credentials on startup
            if not self.google_drive_service.validate_credentials():
                self.logger.error("Google Drive credentials validation failed")
                self.google_drive_service = None
        except Exception as e:
            self.logger.error(f"Failed to initialize Google Drive service: {e}")
            self.google_drive_service = None

    def on_post(self, req, resp):
        if not self.google_drive_service:
            raise falcon.HTTPInternalServerError(
                title="Google Drive Service Unavailable",
                description="Google Drive integration is not properly configured"
            )

        # Validate required parameters
        if not req.media or 'passwd' not in req.media:
            raise falcon.HTTPBadRequest("Missing parameters", "Paper password is required")

        paper_id = self.db.afp.get_paper_id_from_passwd(req.media["passwd"])
        if not paper_id:
            raise falcon.HTTPError(falcon.HTTP_401, title="Unauthorized", description="Invalid paper password")

        with self.db:
            try:
                # Get paper information
                paper_title = self.db.paper.get_paper_title(paper_id) or "Unknown Title"
                pmid = self.db.paper.get_pmid(paper_id) or ""

                # Get author information
                person_id = req.media.get("person_id", "")
                # Use person_name from request if provided (preferred for logged-in user)
                author_name = req.media.get("person_name", "")

                # Fallback to database lookup if no name provided
                if not author_name and person_id:
                    fullname = self.db.person.get_fullname_from_personid("two" + person_id)
                    if fullname:
                        author_name = fullname
                    else:
                        # Fallback to email if name not found
                        author_email = self.db.person.get_email(person_id)
                        if author_email:
                            author_name = author_email

                # Final fallback
                if not author_name:
                    author_name = "Unknown Author"

                # Create folder and spreadsheet
                folder_id = self.google_drive_service.create_or_get_paper_folder(paper_id)
                spreadsheet_url = self.google_drive_service.create_transgenes_spreadsheet(
                    folder_id, paper_id, paper_title, author_name, pmid
                )

                self.logger.info(f"Created transgenes spreadsheet for paper {paper_id}")

                resp.body = json.dumps({
                    'spreadsheet_url': spreadsheet_url,
                    'paper_id': paper_id,
                    'success': True
                })
                resp.status = falcon.HTTP_200

            except Exception as e:
                self.logger.error(f"Error creating transgenes spreadsheet for paper {paper_id}: {e}")
                raise falcon.HTTPInternalServerError(
                    title="Spreadsheet Creation Failed",
                    description="Failed to create Google Spreadsheet. Please try again later."
                )
