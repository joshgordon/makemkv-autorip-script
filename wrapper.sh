#!/bin/bash
# if [ "$USER" != root ] && [ "$SUDO_USER" != root ]; then
# 	echo "This script needs to be executed with sudo!"
# 	exit 1
# fi

# blkid, setcd, udevadm and friends live in sbin, which cron and non-root
# users on Debian often don't have in PATH. Child scripts inherit this.
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

scriptroot=$(dirname "$(realpath "$0")")
userhome=$(eval echo ~"${SUDO_USER:-${USER:-$(id -un)}}")
slackwebhook="$(awk '/^slackwebhook/' "$scriptroot/settings.cfg" | cut -d '=' -f2 | cut -f1 -d"#" | xargs)"
webport="$(awk '/^webport/{print $1}' "$scriptroot/settings.cfg" | cut -d '=' -f2 | cut -f1 -d"#" | xargs)"
autoeject="$(awk '/^autoeject/{print $1}' "$scriptroot/settings.cfg" | cut -d '=' -f2 | cut -f1 -d"#" | xargs)"
webport="${webport:-8080}"


# Update license key from settings.cfg to ~/.MakeMKV/settings.conf MANUALLY
newlicense="$(awk '/^license[ \t]*=/' "$scriptroot/settings.cfg" | head -1 | cut -d '=' -f2- | cut -f1 -d"#" | xargs)"
makemkvconf="$userhome/.MakeMKV/settings.conf"
if [ -n "$newlicense" ]; then
	# A fresh install (e.g. the packaged service user) has no MakeMKV config yet.
	if [ ! -f "$makemkvconf" ]; then
		mkdir -p "$(dirname "$makemkvconf")"
		printf 'app_Key = "%s"\n' "$newlicense" > "$makemkvconf"
	elif grep -q '^app_Key' "$makemkvconf"; then
		oldlicense="$(awk '/^app_Key/{print $3}' "$makemkvconf" | cut -d '=' -f2 | xargs)"
		[ -n "$oldlicense" ] && sed -i "s/$oldlicense/$newlicense/" "$makemkvconf"
	else
		printf 'app_Key = "%s"\n' "$newlicense" >> "$makemkvconf"
	fi
fi

# Update license key automatically from website to ~/.MakeMKV/settings.conf AUTOMATICALLY
#
# newlicense="$(curl -sL https://www.makemkv.com/forum/viewtopic.php?t=1053 | grep -o -P '(?<=\<code\>).*(?=\<\/code\>)')"
# oldlicense="$(awk '/^app_Key/{print $3}' "$userhome/.MakeMKV/settings.conf" | cut -d '=' -f2 | xargs)"
# sed -i "s/$oldlicense/$newlicense/" "$userhome/.MakeMKV/settings.conf"

# Initial search for drives
mapfile -t drives < <(ls /dev/sr* 2>/dev/null)
if [ ${#drives[@]} -eq 0 ]; then
	echo "[ERROR] No optical drives (/dev/sr*) found" >&2
	exit 1
fi
echo "----------------------------"
printf "Found the following devices:\n"
printf '%s\n' "${drives[@]}"
echo "----------------------------"
python3 "$scriptroot/web_status.py" &
WEBPID=$!
trap "kill $WEBPID 2>/dev/null" EXIT
echo "[INFO] Status dashboard: http://$(hostname):${webport}"

if [ -n "$slackwebhook" ]; then
	drives_list=$(printf '`%s` ' "${drives[@]}")
	curl -s -o /dev/null -X POST -H 'Content-type: application/json' \
		--data "{\"text\":\"UltimateRip started on \`$(hostname)\`. Monitoring drives: ${drives_list} Dashboard: http://$(hostname):${webport}\"}" \
		"$slackwebhook"
fi

# Eject all drives to indicate startup
if [ "$autoeject" == "true" ]; then
	for drive in "${drives[@]}"; do eject "$drive" & done
fi

# Create template for forking
discstatus () {
	while true; do
		# Getting the current disc status
		discinfo=$(setcd -i "$drive" 2> /dev/null)

		case "$discinfo" in
			# What to do when the disc is found and ready
			*'Disc found'*)
				echo "[INFO] $drive: disc is ready" >&2;
				unset repeatnodisc;
				unset repeatemptydisc;
				/bin/bash "$scriptroot/autorip.sh" "$drive";
				sleep 10;
				;;
			# What to do when the disc is found, but not yet ready
			*'not ready'*)
				echo "[INFO] $drive: waiting for drive to be ready" >&2;
				unset repeatemptydisc;
				sleep 5;
				;;
			# What to do when the drive tray is open
			*'is open'*)
				if [[ $repeatemptydisc -lt 3 ]]; then
					echo "[INFO] $drive: drive is open" >&2
					repeatemptydisc=$((repeatemptydisc+1))
				fi;
				sleep 5;
				;;
			# What to do when the drive tray is closed, but no disc was recognized
			*'No disc is inserted'*)
				if [[ $repeatnodisc -lt 3 ]]; then
					echo "[WARN] $drive: drive tray is empty" >&2
					repeatnodisc=$((repeatnodisc+1))
				fi;
				unset repeatemptydisc;
				sleep 15;
				;;
			*)
			# What to do when none of the above was the case
				echo "[ERROR] $drive: Confused by setcd -i, bailing out" >&2;
				unset repeatemptydisc;
				eject "$drive"
		esac
	done
}

# Start parallelized jobs for every drive found
for drive in "${drives[@]}"; do discstatus "$drive" & done

# Wait for all jobs to be finished (which will never be the case), but this way you can actually stop the script using "CRTL + C"
wait < <(jobs -p)
