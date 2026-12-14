# The world service: the base image's gateway, apps and coordinator, plus this task's world.
# The gateway boots from /app/world at startup and reports healthy once the world is ready. It reads
# the layout the compiler writes, so each file and folder of world/ is copied to the name the boot
# expects; the package itself is named for what each part holds.
FROM coworker-bench-base:local
COPY ["world/apps.json", "/app/world/mcp_config.json"]
COPY ["world/coworkers.json", "/app/world/coordinator_state/config/config.json"]
COPY ["world/access.json", "/app/world/coordinator_state/fs_tenancy.json"]
COPY ["world/seed/files/", "/app/world/seed_filesystem/"]
COPY ["world/seed/chat/", "/app/world/chat_seed/"]
COPY ["world/seed/calendar/", "/app/world/seed_appsdata/calendar/"]
COPY ["world/seed/mail/", "/app/world/seed_appsdata/mail/"]
COPY ["world/coworkers.oracle.json", "/app/world/gold/coordinator_config.json"]
RUN chmod -R go-rwx /app/world
ENTRYPOINT ["bash", "/opt/coworker-bench/world_entrypoint.sh"]
