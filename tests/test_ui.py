from test_ingest import setup, upload


def test_workspace_assets_and_project_scoped_activity(setup):
    client,settings,project=setup
    page=client.get('/')
    assert page.status_code==200 and '叙片' in page.text
    assert client.get('/ui/app.js').status_code==200
    assert client.get('/ui/style.css').status_code==200
    assert client.get('/ui/.env').status_code==404
    item=upload(client,project,b'pending-media')
    activity=client.get(f'/projects/{project}/activity').json()
    assert activity['media'][0]['id']==item['task_id']
    other=client.post('/projects',json={'name':'其他项目'}).json()['id']
    assert client.get(f'/projects/{other}/activity').json()=={'media':[],'agents':[],'exports':[]}
    assert client.get('/projects/missing/activity').status_code==404
    assert 'source_path' not in str(activity)
