provider "scaleway" {
  # An operator's own admin credentials, from the environment:
  #   SCW_ACCESS_KEY, SCW_SECRET_KEY, SCW_DEFAULT_ORGANIZATION_ID, SCW_DEFAULT_PROJECT_ID.
  # Never the key this root creates: an apply that rotates it would cut itself off.
}
