# SPDX-License-Identifier: Apache-2.0
"""A throwaway OpenLDAP server (slapd with the memberOf overlay, LDAPS with its own CA) for the tests."""
import os
import shutil
import subprocess
import time

BASE = "dc=example,dc=com"
SVC = (f"cn=icc-reader,{BASE}", "reader-pw")
GROUPS = {"IT Team": ["ada", "ben"], "Helpdesk": ["cleo", "ben"], "Staff": ["ada", "ben", "cleo", "dan", "eve"]}
USERS = {"ada": "Ada Admin", "ben": "Ben Baker", "cleo": "Cleo Clark", "dan": "Dan Doe", "eve": "Eve Evans"}


def gdn(name):
    return f"cn={name},ou=groups,{BASE}"


def available():
    return shutil.which("slapd") or os.path.exists("/usr/sbin/slapd")


def ldif():
    out = [f"dn: {BASE}\nobjectClass: dcObject\nobjectClass: organization\no: Example\ndc: example",
           f"dn: {SVC[0]}\nobjectClass: organizationalRole\nobjectClass: simpleSecurityObject\ncn: icc-reader\nuserPassword: {SVC[1]}"]
    out += [f"dn: ou={o},{BASE}\nobjectClass: organizationalUnit\nou: {o}" for o in ("people", "groups")]
    out += [f"dn: uid={u},ou=people,{BASE}\nobjectClass: inetOrgPerson\nuid: {u}\ncn: {n}\ndisplayName: {n}\nsn: {n.split()[1]}\nmail: {u}@example.com\nuserPassword: pw-{u}" for u, n in USERS.items()]
    return "\n\n".join(out) + "\n"


def group_ldif():
    return "\n\n".join(f"dn: {gdn(g)}\nobjectClass: groupOfNames\ncn: {g}\n" + "\n".join(f"member: uid={u},ou=people,{BASE}" for u in us) for g, us in GROUPS.items()) + "\n"


def start(d, port):
    """-> (process, ldaps URL, CA file)"""
    def run(*a, **k):
        subprocess.run(a, check=True, capture_output=True, **k)
    os.makedirs(f"{d}/db")
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "30", "-subj", "/CN=Test CA", "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", f"{d}/ca.key", "-out", f"{d}/ca.pem")
    run("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=localhost", "-keyout", f"{d}/s.key", "-out", f"{d}/s.csr")
    open(f"{d}/ext", "w").write("subjectAltName=DNS:localhost\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n")
    run("openssl", "x509", "-req", "-in", f"{d}/s.csr", "-CA", f"{d}/ca.pem", "-CAkey", f"{d}/ca.key", "-CAcreateserial", "-days", "30", "-extfile", f"{d}/ext", "-out", f"{d}/s.pem")
    open(f"{d}/slapd.conf", "w").write(f"""include /etc/ldap/schema/core.schema
include /etc/ldap/schema/cosine.schema
include /etc/ldap/schema/inetorgperson.schema
modulepath /usr/lib/ldap
moduleload back_mdb
moduleload memberof
TLSCACertificateFile {d}/ca.pem
TLSCertificateFile {d}/s.pem
TLSCertificateKeyFile {d}/s.key
database mdb
maxsize 10485760
suffix "{BASE}"
rootdn "cn=root,{BASE}"
rootpw root-pw
directory {d}/db
access to attrs=userPassword by anonymous auth by * none
access to * by dn.exact="{SVC[0]}" read by self read by * none
overlay memberof
""")
    url, local = f"ldaps://localhost:{port}", "ldapi://" + f"{d}/ldapi".replace("/", "%2F")
    slapd = shutil.which("slapd") or "/usr/sbin/slapd"
    p = subprocess.Popen([slapd, "-f", f"{d}/slapd.conf", "-h", f"{url} {local}", "-d", "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    auth = ["-x", "-H", local, "-D", f"cn=root,{BASE}", "-w", "root-pw"]
    for _ in range(50):
        if subprocess.run(["ldapadd", *auth], input=ldif(), text=True, capture_output=True).returncode == 0:
            break
        time.sleep(0.1)
    subprocess.run(["ldapadd", *auth], input=group_ldif(), text=True, capture_output=True, check=True)  # after the overlay is live: fills memberOf
    return p, url, f"{d}/ca.pem"
