# Resuming from a checkpoint

When a task you claim already has comments:

1. Find the last `checkpoint` comment.
2. Check it against live state before acting on it. Fetch first: you may be
   in a different clone from the session that pushed, and a stale
   remote-tracking ref would read as "never pushed".

   ```bash
   git fetch origin <branch>    # fails if the branch was never pushed
   git branch -a --list '<branch>' 'origin/<branch>'
   git log origin/<branch> -1 --format='%h %s'
   gh pr view <branch> --json state,isDraft,url
   ```

3. Resume from the first step that live state does not confirm. Where the
   comment and live state disagree (the push never landed, the PR was closed),
   live state wins. Post a new checkpoint saying what you found before going
   on.

Any comment after the last checkpoint still outranks the description
and can change what `next` should be.
