"""pcfetch — keep a shared folder of Patent Center's two XML exports current.

Run on a schedule by an administrator. It signs in to USPTO Patent Center as a
dedicated sponsored support-staff account, downloads the Applications export
and a window of the Correspondence export, checks both, publishes them into a
shared folder, and prunes what that folder no longer needs. See README.md
before deploying it.
"""

__version__ = "0.1.2"
