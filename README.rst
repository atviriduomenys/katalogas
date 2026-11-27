.. default-role:: literal

Data catalogue
##############


Lithuania's open data catalogue (data.gov.lt).


Contributing
************

- All development changes goes to `devel` branch, `main` is reserved for
  production releases.

- Follow TDD_ (Test Driven Development) principle.

- Follow DDD_ (Documentation Driven Development) principle.

- Follow `GitHub Flow`_ principle.

.. _TDD: https://en.wikipedia.org/wiki/Test-driven_development
.. _DDD: https://gist.github.com/zsup/9434452
.. _GitHub Flow: https://docs.github.com/en/get-started/quickstart/github-flow

System packages
***************

You can install system dependencies using your OS package manager, or use Nix
for a reproducible development environment. Nix is optional.

**Using Nix (optional, recommended):**

This project uses Nix flakes to manage system development dependencies. `Install
the Nix package manager`_ first, then use `nix develop` to enter the dev shell
which provides Python, Poetry, Node.js, and all required system libraries.

.. _Install the Nix package manager: https://wiki.nixos.org/wiki/Nix_Installation_Guide

Install Nix (single-user, recommended for non-NixOS systems):

.. code:: sh

    curl -L https://nixos.org/nix/install | sh

Or for multi-user installation (requires `sudo`):

.. code:: sh

    curl -L https://nixos.org/nix/install | sh -s -- --daemon

Enable flakes (add to `~/.config/nix/nix.conf`):

.. code:: sh

    mkdir -p ~/.config/nix
    echo "experimental-features = nix-command flakes" >> ~/.config/nix/nix.conf

Enter the development shell (bash by default):

.. code:: sh

    nix develop

Alternative use your prefered shell:

.. code:: sh

    nix develop -c zsh

**Installing Nix via your distribution's package manager:**

Alternatively, you can install Nix from your distro's repositories instead of
using the official installer script. This avoids piping a remote script to
shell. Distro packages may lag behind upstream Nix versions; the project
requires flakes support.

**Debian / Ubuntu:**

.. code:: sh

    sudo apt install nix-setup-systemd
    sudo adduser $(whoami) nix-users

After logging out and back in, enable the unstable channel and update:

.. code:: sh

    nix-channel --add https://nixos.org/channels/nixpkgs-unstable nixpkgs
    nix-channel --update

**Arch Linux:**

.. code:: sh

    sudo pacman -S nix

After installing via your distro package manager, you still need to enable
flakes (see above) before running `nix develop`.

All subsequent commands in this README assume you are inside the `nix develop`
shell.

**Using your OS package manager:**

Alternatively, install the packages listed in `flake.nix` manually using your
OS package manager.

**Required system packages (must use native OS package manager):**

The following packages cannot be managed by Nix and must be installed using
your OS package manager (apt, dnf, pacman, etc.):

- `docker` and `docker compose` — Docker requires systemd/service manager
  integration and root privileges to run the daemon. Nix can only provide the
  Docker CLI, not the running service.

Install Docker using your distribution's package manager and ensure your user
is in the `docker` group:

.. code:: sh

    sudo usermod -aG docker $USER

Then log out and back in for the group change to take effect.


Development environment
***********************

All commands assume you have an active `nix develop` or `poetry env activate`
shell.

From project root directory start with copying over `.env.example` to `.env`:

.. code:: sh

    cp .env.example .env

From project root directory run:

.. code:: sh

    docker compose up -d

Then we can run:

.. code:: sh

    poetry install
    python manage.py migrate --skip-checks
    python manage.py rebuild_search
    python manage.py createinitialrevisions

`--skip-checks` disables Django's system checks. It is needed because the URL
check queries the Site table before migrations run on a fresh database (a
django-cms bootstrapping quirk).

On an empty database, the production page tree and the news (stories)
configuration can be created with (pages are published as the superuser; pages
whose slug already exists are left alone, so it is safe to run again):

.. code:: sh

    python manage.py createsuperuser
    python scripts/create_pages.py

To generate static files run (build the webpack bundles first so
`collectstatic` picks them up):

.. code:: sh

    cd webpack
    npm install
    npm run build
    cd ..
    python manage.py collectstatic

To run the development server:

.. code:: sh

    python manage.py runserver

To run the Django development server (port 8002) and the Celery worker together
with `process-compose`, run from project root:

.. code:: sh

    process-compose up

Before starting, `process-compose` stops the `vitrina` and `celery` Docker
containers (``docker compose stop vitrina celery``), so they do not clash with
the local services. If Docker is not available, this step is skipped with a
warning and the local services still start.

Both processes restart automatically when a `.py` file under `vitrina/`
changes. Stop everything with `Ctrl+C`. To start the Docker containers again
after stopping `process-compose`, run:

.. code:: sh

    docker compose start vitrina celery

To add new language translations (replace en with desired language):

.. code:: sh

    python manage.py makemessages -av1

To generate or update .mo files when .po file is ready:

.. code:: sh

    python manage.py compilemessages

To log into adminer open http://localhost:9000/ in your browser and use credentials in `docker-compose.yml`::

    System: PostgreSQL
    Server: postgres
    Username: adp
    Password: secret
    Database: adp-dev

To use Umami analytics, open http://localhost:3000/ and log in as `admin` / `umami`. Add a website,
then set these values in `.env`::

    UMAMI_SCRIPT_URL=http://localhost:3000/script.js
    UMAMI_WEBSITE_ID=<website id from Umami>

Umami does not count visits from headless browsers.

On test and prod, nginx serves Umami under `/analytics`. The official image cannot use a sub-path, so
build the server image with the prefix::

    docker build --build-arg BASE_PATH=/analytics -t umami-analytics:3.4.0 \
        https://github.com/umami-software/umami.git#v3.4.0

Linting database migrations for backward-incompatibility (the same ``Lint migrations`` check that
CI runs on pull requests) requires postgres and redis to be running, with the database migrated to
the base branch. It lints only the migrations added since the given base commit (pass your pull
request's base branch)::

    poetry run python manage.py lintmigrations --git-commit-id origin/devel --skip-checks

A backward-incompatible migration (dropping/renaming a column, adding a NOT NULL column, etc.) makes
the command exit non-zero. For a deliberate, reviewed exception, exempt a migration by name with
``--ignore-name <migration_name>``.


Scripts that are run periodically:

- Script that adds holiday dates to database:

  .. code:: sh

      python scripts/add_holiday_dates.py


To set up a viisp social account provider:

- Create a viisp_key object in admin panel as a superuser:

  The contents of viisp_key object needs to be an rsa key encoded in base64.
  Example of a fake key can be found in test resources.

- Create viisp provider in admin panel as a superuser:

  The data should be as follows:
  Provider: Viisp
  Name: viisp
  Client_id: viisp
  Sites: Choose the site that matches SITE_ID in settings and points to current domain.
  The host machine should be connected to vpn or whitelisted to be able to access test env of viisp provider.
  All other fields should be left unchanged.

- Create a viisp_token_key object in admin panel as a superuser:

  The contents of viisp_token_key object needs to be a token generated with fernet:

    from cryptography.fernet import Fernet
    key = Fernet.generate_key()

Testing
*******

Docker services (PostgreSQL and Redis) must be running before executing
tests:

.. code:: sh

    docker compose up -d

Compile the Lithuanian translations (needs ``gettext``). Some tests check messages that only our
catalog translates:

.. code:: sh

    python manage.py compilemessages -l lt

Run all tests:

.. code:: sh

    pytest -vvra --tb=short tests

Run a single test:

.. code:: sh

    pytest -vvra --tb=short tests/orgs/test_views.py::test_search_with_query_that_matches_one

.. note::

    Running the full test suite takes approximately 10 to 15 minutes on a fast
    computer.

Smoke tests
***********

Smoke tests drive a *running* Katalogas instance exclusively through the
browser (Playwright/Chromium) — they do not access the database directly.
They register users through the UI, confirm them via e-mails recorded in the
SentMail admin, and exercise organization, resource (dataset, information
system, data service), agent, and admin flows. The instance must run with
``DEBUG`` enabled (fake VIISP login) and provide the admin account from
``docker-compose.yml`` (``test@test.com`` / ``test``).

To run the smoke tests against a freshly initialized (empty) database:

#. Reset the database (stop the app containers first so active connections
   do not block the drop):

   .. code:: sh

       docker compose stop vitrina celery
       docker exec katalogas-postgres-1 psql -U adp -d postgres -c 'DROP DATABASE "adp-dev";'
       docker exec katalogas-postgres-1 psql -U adp -d postgres -c 'CREATE DATABASE "adp-dev" OWNER adp;'

#. Re-initialize and restart the app containers (the container entrypoint
   runs migrations and rebuilds the search index):

   .. code:: sh

       docker compose start vitrina celery
       DJANGO_SUPERUSER_EMAIL=test@test.com DJANGO_SUPERUSER_PASSWORD=test \
         python manage.py createsuperuser --noinput

   (Run ``manage.py`` inside ``nix develop`` or the container.)

#. Wait until the login page responds (the entrypoint needs a minute or two
   to build webpack assets and migrate), then run the suite:

   .. code:: sh

       pytest smoketests --base-url=http://localhost:8000 -vvra --tb=short

All tests are idempotent — they create missing data on first run and reuse
it afterwards, so they can also be pointed at an already running instance:

.. code:: sh

    pytest smoketests --base-url=http://localhost:8000

Pass ``--headed`` (together with a display) to watch the browser while the
tests run.
