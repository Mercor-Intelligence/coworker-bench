resource "gitvane_branch_protection" "main" {
  for_each = local.projects

  project            = gitvane_project.this[each.key].id
  branch             = "main"
  push_access_level  = "no one"
  merge_access_level = "maintainer"
  allow_force_push   = false
}

resource "gitvane_tag_protection" "release" {
  for_each = local.projects

  project             = gitvane_project.this[each.key].id
  tag                 = "v*"
  create_access_level = "maintainer"
}
