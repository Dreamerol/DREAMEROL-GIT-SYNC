<h1 align="center">🌙 DREAMEROL GIT SYNC</h1>

<p align="center">
  <img src="dashboard/hero.jpg" width="100%" alt="Moonlit fantasy artwork with a girl, her dog, a crescent moon and an illuminated city">
</p>



<br>
<br>


**Keep your forks up to date with the Git you already have.**
No GitHub App, no OAuth sign-in and no token to create.

Enter your GitHub name. DREAMEROL GIT SYNC finds your public forks, compares them with their original repositories, and sends the missing commits to your forks on GitHub when you confirm.


<br>
<br>


<p align="center">
  <img src="docs/dashboard.jpg" width="100%" alt="The Dashboard with four example forks, two of them READY TO SYNC">
</p>


<br>
<br>


## Requirements

- Python 3.11 or newer
- Git, already able to push to your forks (HTTPS or SSH)

Nothing else has to be installed.

## Quick start

```bash
git clone https://github.com/Dreamerol/DREAMEROL-GIT-SYNC.git
cd DREAMEROL-GIT-SYNC
python start.py
```

The app opens at `http://127.0.0.1:8002/`. Press **GET STARTED**, enter your GitHub name or the address of your profile, and press **FIND MY FORKS**. The check starts by itself. **Sign out** leaves the account, so that you can enter another one. Press **Ctrl+C** in the terminal to stop the app.

The first time you synchronize, Git may open its own window and ask you to sign in to GitHub, as it does for `git push`. The app never sees your password.

## How it works

1. The app reads the public list of your forks from GitHub. This needs no sign-in; GitHub allows 60 such requests per hour. The first search needs one for each fork; after that the app remembers the originals. When the limit is reached, the app shows what it knows and continues by itself as soon as GitHub allows it. The last results of each account are saved and shown at once, with the time of their check, while a new check runs. After **Sign out** you can choose a remembered account with one click; the × removes it from the list. A fork whose original GitHub has not named yet is shown as PENDING UPSTREAM.
2. Git compares the last commits of the fork and the original. Only when they differ, it downloads the commits into the `data` folder of the app. For a large project the first download can take a while.
3. After you confirm, Git sends the new commits to your fork on GitHub.

## Private forks and SSH

Private forks and profiles that GitHub hides from the public are not in the public list, and forks from the list use HTTPS. For a private fork, or for SSH, type the full path of the folder with your own clones where you would enter a GitHub username. Each clone needs two remotes: `origin` is your fork, `upstream` is the original.

```bash
git clone git@github.com:YOU/PROJECT.git
cd PROJECT
git remote add upstream https://github.com/OWNER/PROJECT.git
```

## What the states mean

| State | Meaning |
|---|---|
| UP TO DATE | The fork has the same last commit as the original. |
| READY TO SYNC | The fork only misses commits of the original. |
| PENDING UPSTREAM | GitHub has not named the original of the fork yet. The app asks again at the next check. |
| UNSYNCABLE | The fork has commits of its own, or no branch with the name of the original's main branch. It is never changed. |
| NOT CHECKED | The check failed. The reason is shown next to the fork. |

## Command line

```bash
python main.py --github YOU --dry-run
python main.py --github YOU
python main.py --github YOU --repo YOU/PROJECT
python main.py FOLDER
```

`--dry-run` only shows the states. Without it, the app asks you to type `SYNC` before it changes anything.

## Safety

- Only the main branch of the original is synchronized, to the branch with the same name in your fork.
- The push is never forced. If your fork received a new commit in the meantime, the server refuses the push and nothing is lost.
- The files, branches and unsaved work in your own clones are not touched. Run `git pull` there when you want the new commits too.
- The dashboard answers only your own computer. The chosen names, folders and the history stay in the `data` folder.
- Your Git hooks still run and can stop a push.

If your organization does not allow automation with Git, ask its administrator first.

## Tests

```bash
pip install -r requirements-dev.txt
python tests/run.py
```

The tests use temporary Git repositories. They need no network and no GitHub account.

## License

[MIT](LICENSE). Made with ❤️ by [Dreamerol](https://github.com/Dreamerol).
