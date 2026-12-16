# openIMIS Backend productpackage reference module

## Program membership

The programs a user belongs to are core UserBusinessAccess links of type
`PROGRAM` (`Program.user` is deprecated). See the "Program membership of users
(UBA)" section of [docs/program-link.md](docs/program-link.md).

## Program links

Domain elements (products, benefit plans...) attach to a program through one
generic table, `tblProgramLink`, keyed by content type and element UUID. See
[docs/program-link.md](docs/program-link.md) for the registry, the services,
the form integration through core's mutation signals, row security and the
GraphQL API.

Tests run from the openIMIS assembly (`openIMIS/`):

```bash
python manage.py test --keepdb program
```
This repository holds the files of the openIMIS Backend Cheque Santé reference module. 

It is dedicated to be deployed as a module of [openimis-be_py](https://github.com/openimis/openimis-be_py). 

 Start creating openimis-be-cs_py module.

- from an empty repository folder

  - clone the repository or donwload the file (cs)

  - checkout to the develop branch by executing the command

  - within openimis-be-cs_py, create the sub repository named cs

  - prepare your module to be mounted via pip: create and 
  complete the /openimis-be-cs_py/ by creating or copying the setup.py, MANIFEST.in, 
  LICENSE.md and README.md (if not created), ... files (the files could be copied from product module and 
  being adpted to productpackage module needs.

  - create the file /openimis-be-cs_py/cs/urls.py (even empty) 
   with content: urlpatterns = []

  - from /openimis-be_py/openIMIS: register your module in the pip requirements of openIMIS,
    referencing your 'local' codebase: pip install -e ../../openimis-be-cs_py/

  - register your module to openIMIS django site in /openimis-be_py/openimis.json