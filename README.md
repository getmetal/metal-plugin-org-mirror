# Metal plugin for your Claude organization

This template keeps your Claude Team or Enterprise organization on the latest version of the [Metal plugin](https://github.com/getmetal/metal-plugins), with nobody uploading a ZIP. You create a private copy of this repository in your GitHub organization and connect it to Claude with Sync from GitHub. A daily workflow in your copy then brings in each new Metal release, and Claude syncs it to your members.

## How it works

- Your copy holds the Claude marketplace file, `.claude-plugin/marketplace.json`, and the Metal plugin, `plugins/metal/`, as of the latest Metal release when the template was last updated.
- Once a day at 10:17 UTC, and whenever you run it by hand, the Sync Metal plugin workflow (`.github/workflows/sync-metal-plugin.yml`) checks for a newer release of `getmetal/metal-plugins`. When there is one, it opens a pull request that replaces the marketplace file and the plugin folder with that release's copies, including deleting files the release removed, and then merges it. When there isn't, it changes nothing.
- Claude syncs your organization's marketplace when a pull request that bumps the plugin version is merged. A direct push to the default branch doesn't trigger a sync, so the workflow always goes through a pull request. A sync can take up to 30 minutes, and members get the new version on their next session or plugin refresh.
- The workflow uses only the repository's built-in `GITHUB_TOKEN` and needs no secrets. Metal has no access to your GitHub organization. The workflow reads Metal's public releases, and every change it makes is a pull request you can review in your copy. It merges each Metal release without waiting for a review; to review each one first, keep a required review (step 3).
- Its commits and merges are made through the GitHub API, so GitHub signs them, and a rule that requires signed commits doesn't block them. It merges with a squash or a merge commit, never a rebase, because GitHub doesn't sign rebased commits.
- Don't edit `.claude-plugin/marketplace.json` or `plugins/metal/` in your copy. The next update replaces them.

## Before you start

You need:

- A Claude Team or Enterprise organization with Cowork and Skills turned on.
- A Claude Owner or Primary Owner who is also an admin of the new repository in GitHub. Claude checks the admin access through that person's own GitHub connection.
- Someone who can install a GitHub App on the repository and change its Actions settings, usually a GitHub organization owner.

## Set up your copy

### 1. Create a private repository from the template

1. On [getmetal/metal-plugin-org-mirror](https://github.com/getmetal/metal-plugin-org-mirror), select **Use this template** > **Create a new repository**.
2. Choose your GitHub organization as the owner, name the repository, for example `metal-plugin`, and set it to **Private**. Claude syncs only private and internal repositories.
3. Select **Create repository**.

### 2. Let the workflow open and merge pull requests

In the new repository, open **Settings** > **Actions** > **General**:

1. Under **Actions permissions**, make sure Actions can run in this repository. If your organization allows only selected actions, allow `actions/checkout`, the only action the workflow uses.
2. Under **Workflow permissions**, select **Read and write permissions** and check **Allow GitHub Actions to create and approve pull requests**.
3. Select **Save**.

If these options are greyed out, an organization owner first allows them for the organization under the organization's **Settings** > **Actions** > **General**.

### 3. Check the branch rules

Check the repository's **Settings** > **Rules** > **Rulesets** and **Settings** > **Branches**, and your organization's rulesets. No rule on the default branch may:

- require an approving review before merging;
- require status checks to pass, because pull requests that a workflow opens don't start other workflows, so a required check never reports;
- restrict who can merge in a way that excludes GitHub Actions.

A rule that requires signed commits is fine. Keep squash merging or merge commits allowed under **Settings** > **General** > **Pull Requests**; both are on by default. The workflow doesn't rebase, so a repository that allows only rebase merging can't merge its pull requests.

If you keep a required review, the workflow still opens each pull request, but the run fails and the pull request waits until someone approves and merges it. Merging it by hand triggers the sync in the same way.

### 4. Install the Claude GitHub App

Install the Claude GitHub App on your GitHub organization, give it access to the new repository, and approve its **Webhooks (Read & Write)** permission. You can also install it from the **Install the Claude GitHub App** link in Claude's Sync from GitHub dialog in the next step. If GitHub shows "Claude is requesting updated permissions" for an existing installation, a repository or organization admin approves it.

### 5. Connect the repository in Claude

As a Claude Owner or Primary Owner who is an admin of the repository:

1. Open **Organization settings** > **Plugins & skills** and select **Add** > **Sync from GitHub**. On some layouts this is **Add plugins** > **Sync from GitHub**.
2. If asked, select **Connect to GitHub** and authorize it.
3. Choose your new repository. If it isn't listed, the Claude GitHub App doesn't have access to it yet; see step 4.
4. Keep **Sync automatically** on.
5. Choose the **Default access** for your members, such as **Installed by default** or **Available to install**.
6. Select **Create**.

The marketplace page shows **Last synced** once the first sync finishes. If it shows **No webhook yet**, select **Configure webhook** > **Enable webhook**.

### 6. Add the Metal connector if you don't have it

Claude doesn't add a plugin's connector for you. If **Organization settings** > **Connectors** doesn't already list Metal, add it there with the `url` from `plugins/metal/.mcp.json` in your copy. Each member then connects their own Metal account.

### 7. Remove the Metal plugin you uploaded as a ZIP

If you installed Metal earlier by uploading a release ZIP, remove that copy once the synced Metal plugin appears. In **Organization settings** > **Plugins & skills**, open the **Inventory** tab, find the Metal plugin from your uploaded marketplace, and delete it from the menu at the end of its row. Don't use **Delete source** on the synced marketplace; it removes every plugin in it for every member.

### 8. Run the workflow by hand

1. In your repository, open **Actions** > **Sync Metal plugin** and select **Run workflow**.
2. When the run finishes, open it. If your copy already has the latest release, the run reports that there is nothing to do. Otherwise it reports the pull request it opened and merged, and Claude syncs the new version within about 30 minutes.

After this, new Metal releases reach your members within about a day with nobody acting.

## Troubleshooting

| What you see | What to do |
|---|---|
| The run fails with "GitHub Actions is not permitted to create or approve pull requests" | Turn on **Allow GitHub Actions to create and approve pull requests** (step 2). |
| The run fails with "Could not merge ... It stays open" | A branch rule blocked the merge, or the repository allows only rebase merging (step 3). Change the rule or setting, or approve and merge the pull request by hand. |
| Claude shows an older version than the repository | Check **Last synced** on the marketplace page, and select **Re-sync** if it is behind. Members get the new version on their next session or plugin refresh. |
| "Cannot access repository" in Claude | The Owner connecting the repository needs admin on it, and the Claude GitHub App needs access to it with **Webhooks (Read & Write)** approved. |

The workflow updates only the Metal plugin. To pick up a newer version of the workflow itself, copy `.github/` from this template into your repository.

## For Metal maintainers

- `.github/scripts/sync_metal_plugin.py` does the sync, with only the Python standard library.
- In `getmetal/metal-plugin-org-mirror`, the workflow opens the update pull request but doesn't merge it, because the `getmetal` ruleset requires an approval. Approve and merge it to update the template's snapshot of the plugin.
- Pin every action to a full commit SHA, as the `getmetal` organization requires.
