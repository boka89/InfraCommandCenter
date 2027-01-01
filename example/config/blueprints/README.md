# Blueprints

Standards for **new** sites and apps. What already exists is not changed by them.

- `network.yaml`: VLANs and addressing of a new site
- `sites/branch.yaml`: what a new branch office consists of
- `templates/web-app/`: a container with a web page, for Docker Compose

Files in `templates/` contain `[[name]]` placeholders. They are filled in when something is built.
