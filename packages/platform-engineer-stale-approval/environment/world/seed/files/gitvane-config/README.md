# gitvane-config

Groups, projects, members and protection rules for gitvane.lazuritpay.example, as Terraform.

Owner: Platform. State is in the platform S3 bucket.

| file | what |
|---|---|
| teams.tf | teams, their projects, their members and the role they get |
| projects.tf | projects and merge request settings |
| memberships.tf | turns teams.tf into project memberships; platform group ownership |
| protection.tf | protected branches and tags |

CI (pipeline `platform/gitvane-config`) runs `terraform apply` at :00 and :30 every hour from this folder.
Run `terraform plan` locally if you want to see a change before the next apply.

New team member: add their username to the team's `members`. New project: add it to `projects` in
projects.tf and to the owning team in teams.tf.
