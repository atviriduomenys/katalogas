from urllib.parse import urljoin

from signxml import XMLSigner, methods
from signxml.algorithms import SignatureMethod
from signxml.algorithms import DigestAlgorithm
from signxml.algorithms import CanonicalizationMethod
from lxml import etree as ET
from xml.dom import minidom
from bs4 import BeautifulSoup
from stringcase import snakecase
from requests import post
from vitrina.settings import VIISP_PROXY_AUTH, VIISP_PID
import zipfile
import io
import logging
import requests

logger = logging.getLogger(__name__)


providers = (
    "auth.lt.identity.card",
    "auth.lt.bank",
    "auth.signatureProvider",
    "auth.login.pass",
    "auth.lt.government.employee.card",
    "auth.tsl.identity.card",
)

attributes = (
    "lt-company-code",
    "lt-personal-code",
)

USER_INFORMATION = ("firstName", "lastName", "email", "phoneNumber", "companyName", "proxyType")

callback_url = "/accounts/viisp/complete-login"
callback_url_token = "/accounts/viisp/complete-login/{}"
PID = VIISP_PID
CUSTOM_DATA_PARTNER_REGISTRATION = "adp-partner-registration-req"

envelope = (
    '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:aut="http://www.epaslaugos.lt/services/authentication" xmlns:xd="http://www.w3.org/2000/09/xmldsig#">\n'
    "<soapenv:Header/>\n"
    "<soapenv:Body>\n"
    "{}"
    "</soapenv:Body>\n"
    "</soapenv:Envelope>"
)
headers = {"Content-Type": "text/xml; charset=utf-8"}


def _create_base(base_element_name):
    doc = minidom.Document()
    xml = doc.createElement(base_element_name)
    xml.setAttribute("xmlns:authentication", "http://www.epaslaugos.lt/services/authentication")
    xml.setAttribute("xmlns:dsig", "http://www.w3.org/2000/09/xmldsig#")
    xml.setAttribute("xmlns:ns3", "http://www.w3.org/2001/10/xml-exc-c14n#")
    xml.setAttribute("id", "uniqueNodeId")
    doc.appendChild(xml)
    return doc, xml


def _add_elements(base, xml, elements, element_name=None, element=None):
    for item in elements:
        if element_name:
            element = base.createElement(element_name)
        element.appendChild(base.createTextNode(item))
        xml.appendChild(element)
    return base


def _sign_xml(xml, key):
    root = ET.fromstring(xml.toxml())
    signer = XMLSigner(
        method=methods.enveloped,
        signature_algorithm=SignatureMethod.RSA_SHA256,
        digest_algorithm=DigestAlgorithm.SHA256,
        c14n_algorithm=CanonicalizationMethod.EXCLUSIVE_XML_CANONICALIZATION_1_0,
    )
    ns = {None: signer.namespaces["ds"]}
    signer.namespaces = ns
    ET.cleanup_namespaces(root)
    signed_root = signer.sign(root, key=key, reference_uri="uniqueNodeId")
    return ET.tostring(signed_root, encoding="utf-8")


def _generate_xml(base_element_name):
    base, xml = _create_base(base_element_name)
    pid = base.createElement("authentication:pid")
    pid.appendChild(base.createTextNode(PID))
    xml.appendChild(pid)
    return base, xml


def get_response_with_ticket_id(key, domain, token=None):
    signed_xml = create_signed_authentication_request_xml(key, domain, token)
    soap_request = envelope.format(signed_xml)
    try:
        resp = post(VIISP_PROXY_AUTH, data=soap_request)
        resp.raise_for_status()
    except requests.exceptions.RequestException as e:
        logger.exception("VIISP ticket request to %s failed: %s", VIISP_PROXY_AUTH, e)
        error_data = {}
        error_data["error_response"] = e.response
        error_data["error_response_text"] = e.response.text if e.response is not None else str(e)
        return None, error_data
    return _parse_ticket_id(resp.text), None


def get_response_with_user_data(ticket_id, key):
    signed_xml = create_signed_authentication_data_request_xml(ticket_id, key)
    soap_request = envelope.format(signed_xml)
    try:
        resp = post(VIISP_PROXY_AUTH, data=soap_request)
        resp.raise_for_status()
    except requests.exceptions.RequestException as e:
        logger.exception("VIISP user-data request to %s failed: %s", VIISP_PROXY_AUTH, e)
        return None
    data = _parse_user_data(resp.text)
    data["ticket_id"] = ticket_id
    return data


def create_signed_authentication_request_xml(key, domain, token=None):
    base, xml = _generate_xml("authentication:authenticationRequest")
    _add_elements(base, xml, providers, element_name="authentication:authenticationProvider")
    _add_elements(base, xml, attributes, element_name="authentication:authenticationAttribute")
    _add_elements(base, xml, USER_INFORMATION, element_name="authentication:userInformation")
    if token:
        _add_elements(
            base,
            xml,
            (urljoin(domain, callback_url) + "/{}".format(token),),
            element_name="authentication:postbackUrl",
        )
    else:
        _add_elements(
            base,
            xml,
            (urljoin(domain, callback_url),),
            element_name="authentication:postbackUrl",
        )
    _add_elements(base, xml, ("correlationData",), element_name="authentication:customData")
    signed_xml = _sign_xml(xml, key).decode("utf-8")
    return signed_xml


def create_signed_authentication_data_request_xml(ticket_id, key):
    base, xml = _generate_xml("authentication:authenticationDataRequest")
    ticket = base.createElement("authentication:ticket")
    ticket.appendChild(base.createTextNode(ticket_id))
    xml.appendChild(ticket)

    include_source_data = base.createElement("authentication:includeSourceData")
    include_source_data.appendChild(base.createTextNode("true"))
    xml.appendChild(include_source_data)
    signed_xml = _sign_xml(xml, key).decode("utf-8")
    return signed_xml


def _parse_ticket_id(xml_string):
    soup = BeautifulSoup(xml_string, features="xml")
    ticket = soup.find("ticket")
    if ticket:
        ticket_id = ticket.text
        return ticket_id


def _parse_user_data(xml_string):
    soup = BeautifulSoup(xml_string, features="xml")
    user_data = {}
    authentication_attributes = soup.find_all("authenticationAttribute")
    for auth_attr in authentication_attributes:
        attribute = auth_attr.find("attribute").text
        if attribute == "lt-company-code":
            value = auth_attr.find("value").text.strip()
            user_data[snakecase(attribute)] = value
        if attribute == "lt-personal-code":
            value = auth_attr.find("value").text.strip()
            user_data["personal_code"] = value
    user_information_data = soup.find_all("userInformation")
    for u_i_data in user_information_data:
        information = u_i_data.find("information").text
        if information in USER_INFORMATION:
            user_data[snakecase(information)] = u_i_data.find("value").text.strip()
    return user_data


def read_adoc_file(adoc_file):
    file = adoc_file.read()
    opened_zip = zipfile.ZipFile(io.BytesIO(file), "r")
    xml_strings = []
    signable_metadata_files = [
        file_name for file_name in opened_zip.namelist() if "metadata/signableMetadata0.xml" in file_name
    ]

    for file in signable_metadata_files:
        with opened_zip.open("metadata/signableMetadata0.xml") as signature_xml:
            xml_strings.append(signature_xml.read())
    return xml_strings


def parse_adoc_xml_signature_data(xml_strings):
    sa_company_codes = []
    for xml_string in xml_strings:
        soup = BeautifulSoup(xml_string, features="xml")
        signature_authors = soup.find("sig:authors")
        sa_company_codes += [result.text for result in signature_authors.find_all("sig:code")]
    return sa_company_codes
