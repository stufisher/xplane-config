FROM condaforge/miniforge3

# The updater runs git; Python before 3.12.16 trusts compromised certificates
RUN mamba create -y -n plan "python>=3.12.16,<3.13" git \
    && mamba clean -afy
ENV PATH=/opt/conda/envs/plan/bin:$PATH

# The branch or tag to run; the update button only pulls on main
ARG REF=main
WORKDIR /app
RUN git clone --branch "$REF" https://github.com/stufisher/xplane-config . \
    && pip install --no-cache-dir -e "./plan[mariadb]"

# REVIEW: 1 serves the flight log and planner, with no sim connection
# PLAN_DB_URL: the MariaDB flight log's URL, empty for SQLite in /data
# XPLANE_HOST: the machine running X-Plane, not used by REVIEW
ENV REVIEW="" \
    PLAN_DB_URL="" \
    XPLANE_FOLDER=/xplane \
    XPLANE_HOST=host.docker.internal \
    NICEGUI_STORAGE_PATH=/data

VOLUME /data
EXPOSE 8080

ENTRYPOINT ["tini", "--", "bash", "/app/plan/scripts/docker-entrypoint.sh"]
