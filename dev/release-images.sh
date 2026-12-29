#!/usr/bin/env bash
# Build on a read-only runner. The publisher never builds or runs the images.
set -euo pipefail
cd "${GITHUB_WORKSPACE:?}"
tag=${GITHUB_REF_NAME:?}
version=${tag#v}
out=${RUNNER_TEMP:?}/release
skopeo=(docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp)
if [[ $1 == publish ]]; then
    skopeo+=(-v "$out:/release:ro" -v "$HOME/.docker/config.json:/auth.json:ro" -e REGISTRY_AUTH_FILE=/auth.json)
else
    mkdir "$RUNNER_TEMP/scan"
    skopeo+=(-v "$out:/release" -v "$RUNNER_TEMP/scan:/scan")
fi
skopeo+=(quay.io/skopeo/stable:v1.25.1@sha256:631d526ea5e168a763adff31971de589544ead80185075fdd23e0bf460ca43f0)

# An annotated tag points to a tag object, not directly to a commit.
check_tag() {
    local ref
    ref=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$tag" --jq .object)
    if [[ $(jq -r .type <<<"$ref") == tag ]]; then
        ref=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/$(jq -er .sha <<<"$ref")" --jq .object)
    fi
    jq -e --arg sha "$GITHUB_SHA" '.type == "commit" and .sha == $sha' <<<"$ref" >/dev/null || {
        echo "Tag no longer points at the build commit" >&2; exit 1;
    }
}

if [[ $1 == publish ]]; then
    check_tag
    # The list includes drafts, unlike the release-by-tag endpoint.
    state=$(gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/releases?per_page=100" |
        jq -r --arg tag "$tag" '.[][] | select(.tag_name == $tag) | .draft')
    [[ $(<"$out/commit") == "$GITHUB_SHA" ]]
    (cd "$out" && sha256sum -c heavy-flow-install.tar.gz.sha256)
    case $state in
        '') gh release create "$tag" --verify-tag --draft --generate-notes ;;
        true) ;;
        *) echo "Release already exists" >&2; exit 1 ;;
    esac
    gh release upload "$tag" "$out/heavy-flow-install.tar.gz"{,.sha256} --clobber
    for name in heavy-flow heavy-flow-worker; do
        check_tag
        src=oci:/release/$name:release
        dest=docker://ghcr.io/gcs8/$name:$version
        digest=$(<"$out/$name.digest")
        [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]
        "${skopeo[@]}" inspect --raw "$src" > "$RUNNER_TEMP/current"
        echo "${digest#sha256:}  $RUNNER_TEMP/current" | sha256sum -c -
        if "${skopeo[@]}" inspect --raw "$dest" > "$RUNNER_TEMP/current"; then
            echo "Checking existing $name:$version"
        else
            # Skopeo 1.25: 2 means not found. Auth and network failures are fatal.
            [[ $? == 2 ]] || exit 1
            "${skopeo[@]}" copy --all --preserve-digests "$src" "$dest"
            "${skopeo[@]}" inspect --raw "$dest" > "$RUNNER_TEMP/current"
        fi
        echo "${digest#sha256:}  $RUNNER_TEMP/current" | sha256sum -c -
        printf '%s: %s\n' "$name" "$digest" >> "$GITHUB_STEP_SUMMARY"
    done
    check_tag
    gh release edit "$tag" --draft=false
    exit 0
fi

[[ $1 == build ]]
printf '%s\n' "$GITHUB_SHA" > "$out/commit"
for target in app worker; do
    name=heavy-flow
    if [[ $target == worker ]]; then name=heavy-flow-worker; fi
    repo=localhost:5000/stage/$target
    docker buildx build --target "$target" --platform linux/amd64,linux/arm64 \
        --label "org.opencontainers.image.revision=$GITHUB_SHA" --build-arg "COMMIT=$tag" \
        --provenance=mode=max --sbom=true --push --metadata-file "$RUNNER_TEMP/$target.json" -t "$repo:$version" .
    digest=$(jq -er '.["containerimage.digest"]' "$RUNNER_TEMP/$target.json")
    src=oci:/release/$name:release
    "${skopeo[@]}" copy --all --preserve-digests --src-tls-verify=false "docker://$repo@$digest" "$src"
    printf '%s\n' "$digest" > "$out/$name.digest"
    for arch in amd64 arm64; do
        archive=$RUNNER_TEMP/scan/image.tar
        image=hf-$target:$arch
        rm -f "$archive"
        "${skopeo[@]}" --override-arch "$arch" copy "$src" "docker-archive:/scan/image.tar:$image"
        python3 scripts/check_image.py "$archive" "$arch"
        "$RUNNER_TEMP/trivy" image --config= --ignorefile= --disable-telemetry --skip-version-check \
            --db-repository mirror.gcr.io/aquasec/trivy-db:2 --input "$archive" --scanners vuln --pkg-types os,library \
            --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1
        docker load -i "$archive"
        run=(docker run --rm --platform "linux/$arch" --network none --read-only --cap-drop ALL --security-opt no-new-privileges)
        if [[ $target == worker ]]; then
            "${run[@]}" "$image" python -c 'import app.worker; import subprocess; subprocess.run(["clickhouse", "client", "--version"], check=True)'
        else
            id=$("${run[@]}" -d "$image")
            trap 'docker rm -f "$id"' EXIT
            for _ in {1..60}; do
                if docker exec "$id" python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/livez', timeout=2)" 2>/dev/null; then break; fi
                sleep 1
            done
            docker exec "$id" python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/livez', timeout=2)"
            docker rm -f "$id"
            trap - EXIT
        fi
    done
done
