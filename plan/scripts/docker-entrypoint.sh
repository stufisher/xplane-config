#!/bin/bash
# Starts plan-ui from the container's environment; arguments are passed on
if [[ "$REVIEW" == "1" || "$REVIEW" == "true" ]]; then
    exec plan-ui --xplane-dir "$XPLANE_FOLDER" --review "$@"
else
    exec plan-ui --xplane-dir "$XPLANE_FOLDER" --host "$XPLANE_HOST" --keep-running "$@"
fi
