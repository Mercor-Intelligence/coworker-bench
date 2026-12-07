locals {
  team_memberships = flatten([
    for team, t in local.teams : [
      for p in t.projects : [
        for u in t.members : { team = team, project = p, user = u, role = t.role }
      ]
    ]
  ])
}

data "gitvane_group" "top" {
  for_each  = toset(["payments", "merchant", "data", "mobile"])
  full_path = each.key
}

data "gitvane_user" "member" {
  for_each = toset(concat(flatten([for t in local.teams : t.members]), local.platform))
  username = each.key
}

resource "gitvane_project_membership" "team" {
  for_each = { for m in local.team_memberships : "${m.project}/${m.user}" => m }

  project      = gitvane_project.this[each.value.project].id
  user_id      = data.gitvane_user.member[each.value.user].id
  access_level = each.value.role
}

resource "gitvane_group_membership" "platform" {
  for_each = { for pair in setproduct(keys(data.gitvane_group.top), local.platform) : "${pair[0]}/${pair[1]}" => pair }

  group_id     = data.gitvane_group.top[each.value[0]].id
  user_id      = data.gitvane_user.member[each.value[1]].id
  access_level = "owner"
}
