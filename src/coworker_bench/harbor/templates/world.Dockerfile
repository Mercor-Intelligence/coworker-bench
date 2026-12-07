# The world service: the base image's gateway, apps and coordinator, plus this task's world.
# The gateway boots from /app/world at startup and reports healthy once the world is ready. It reads
# the layout the compiler writes, so each file and folder of world/ is copied to the name the boot
# expects; the package itself is named for what each part holds.
FROM {base_image}
{world_copy_lines}
RUN chmod -R go-rwx /app/world
ENTRYPOINT ["bash", "/opt/coworker-bench/world_entrypoint.sh"]
